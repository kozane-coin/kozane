"""Chain: UTXO, PoW, per-block difficulty adjustment, most-cumulative-work branch wins.

No premine: the genesis block cannot have outputs. No developer reward, no treasury.
P2P, mempool and storage live in node.py.
"""
from __future__ import annotations

import struct
import time as _time
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from . import composite, randomx
from .composite import h2

COIN = 10 ** 8
HASH_LEN = 64


class ValidationError(Exception):
    pass


@dataclass(frozen=True)
class Params:
    target_spacing: int = 120            # target block interval (seconds)
    retarget_window: int = 30            # recent blocks used for retargeting
    max_target: int = (1 << 256) - 1 >> 12
    initial_reward: int = 50 * COIN
    halving_interval: int = 1_050_000    # about 4 years at 120 s
    coinbase_maturity: int = 100
    max_block_bytes: int = 8_000_000     # large because signatures are ~22 KB per input
    max_future_drift: int = 10 * 60      # shorter than the 1-hour retarget window
    checkpoints: tuple = ()              # ((height, block id), ...) appended at each release
    randomx_epoch: int = 2048            # RandomX key change interval (blocks)
    randomx_lag: int = 64                # delay before a key change takes effect (blocks)
    genesis_message: bytes = b"KOZANE mainnet - replace with a news headline at launch"
    genesis_time: int = 1_800_000_000    # genesis is identical for everyone (no outputs, fixed time)
    genesis_nonce: int = 0               # precomputed genesis nonce (only speeds up startup)
    genesis_id: bytes = b""              # expected genesis block id; empty = not pinned yet

    @property
    def chain_id(self) -> bytes:
        """Network identifier mixed into every sighash, so signatures cannot be replayed across networks."""
        return h2(b"KOZANE-NET" + self.genesis_message)

    def reward(self, height: int) -> int:
        if height == 0:
            return 0                     # no premine
        halvings = (height - 1) // self.halving_interval
        return 0 if halvings >= 64 else self.initial_reward >> halvings


NETWORKS = {
    # Mainnet. genesis_message and genesis_time are set on launch day.
    "main": Params(genesis_message=b'KOZANE mainnet 2026-12-12 | Bitcoin block 979785 00000000000000000001ef81fd54b3db211d36cc11615bb4ad9254757b47e6c9', genesis_time=1797066600, genesis_nonce=213,
                   genesis_id=bytes.fromhex("d9634605e98e687c3399943ac7ea6551ef35e75664f9ca0ef1fc27324979a3ec"
                                            "09d4a60892de182ef64bdc61abcd90cbbcc17927d5fce4f7fc243cab6d75ac2d"),
                   checkpoints=(
                       (550, bytes.fromhex("e5eecb7e67eecae4caebfd8c1811c9c110f71e9ee38e51011b65c772c7acd239"
                                           "90f411690da71a8d79df4f91b4b73441c2f406419fdee5adf41745847cb8fba6")),
                       (2000, bytes.fromhex("e830371c148dd99c092789116f29bb327c45687040eb944fcc60bcdf17822cc7"
                                            "0b75c21014672296037e18d9f146c87c68b93b31bf693752f86ca360900721ab")),
                       (6177, bytes.fromhex("ed1a5d82119b73613dae4b37a8f37ca23ff0166639eba9cbb53870f34b643411"
                                            "e3a5e5ea25d4aad083248843499d90b261f61ca06840b8be4f684b29caa24d40")),
                       (6907, bytes.fromhex("7ab346b872a2750889dbb506aa3fcfb01ef577385690ffc0d7fcf620dba4c663"
                                            "1af5811896ce709d7e9ff526d06ac0892eabe5313a69341bcb3eaac69b597f57")),
                       (6963, bytes.fromhex("c5996d00ea1c25aa161d0c629867c9271cb76bcd188c826a9d74d0df19afe80e"
                                            "2fdb2f2cfbc93a57172ed86617bc518fcce28c7ce9c4ff4ca49c9b93877f8a17")),
                       (9711, bytes.fromhex("05853e83b7afcd95533554c299fe26a7781409324c1590d2c3241b960ae13681"
                                            "cfee4e62d483cbd09633589a51db81dd2c2ccc3ae1fedcddaab452a018a43dd9")),
                   )),
    "test": Params(genesis_message=b"KOZANE testnet 2026-12", genesis_time=1_796_083_200, genesis_nonce=9955,
                   genesis_id=bytes.fromhex("3406e8f5c712751ec28feceeff7425474c1ba63311d7b59a83b2eb28b5e2e44f"
                                            "0b6ae0cacbb121786a3e2852bcf4a15217f3e001978dd01b59889552c148ef96"),
                   checkpoints=(
                       (1222, bytes.fromhex("850ce6059f0b78b0cbc782b93b0e5bf30707817fb33e22ef3309284eb0b27719"
                                            "c22d85839482db0aa814d24f507a4d357f88c77e0a2bd88dd2503e7ec9ad914a")),
                   )),
    # Local testing: trivial difficulty, coinbase spendable almost immediately.
    "regtest": Params(target_spacing=10, max_target=(1 << 256) - 1 >> 3, coinbase_maturity=2,
                      max_future_drift=2 * 60 * 60,   # local mining can run ahead of the clock
                      genesis_message=b"KOZANE regtest", genesis_time=1_796_083_200,
                      genesis_id=bytes.fromhex("cd9f5b5ea7f95344684fec28c96df31eb8e7a7c580f8589056b0b7a49f1cd600"
                                               "cb4094417d0be5025ebbce7ecb9b36f7c8154faf62a5deb8b42ced0b46089753")),
}

GENESIS_POW_KEY = b"KOZANE-RandomX-genesis-key"
LEDGERS_KEPT = 6                 # ledgers of recently accepted blocks kept in memory (see Chain._utxo_at)


def pow_hash(header: bytes, key: bytes = GENESIS_POW_KEY) -> int:
    """RandomX v2 (custom salt). The chain chooses the key (Chain.pow_key)."""
    return int.from_bytes(randomx.hash(key, header), "big")


def _var(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


class _Reader:
    """Reader for serialized data. Raises ValidationError when data runs out."""
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def take(self, n: int) -> bytes:
        if n > len(self.data) - self.pos:
            raise ValidationError("truncated data")
        self.pos += n
        return self.data[self.pos - n:self.pos]

    def u32(self) -> int:
        return struct.unpack(">I", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack(">Q", self.take(8))[0]

    def var(self) -> bytes:
        return self.take(self.u32())


@dataclass(frozen=True)
class Tx:
    inputs: tuple = ()        # ((txid, index), ...)
    outputs: tuple = ()       # ((address, amount), ...)
    extra: bytes = b""        # coinbase: height (8 bytes) + optional message
    witnesses: tuple = ()     # ((composite pubkey, composite sig), ...) one per input; repeats of an address use (b"", b"")
    version: int = 1

    def base(self) -> bytes:
        out = struct.pack(">II", self.version, len(self.inputs))
        for txid, index in self.inputs:
            out += txid + struct.pack(">I", index)
        out += struct.pack(">I", len(self.outputs))
        for address, amount in self.outputs:
            out += address + struct.pack(">Q", amount)
        return out + _var(self.extra)

    def full(self) -> bytes:
        out = self.base() + struct.pack(">I", len(self.witnesses))
        for pub, sig in self.witnesses:
            out += _var(pub) + _var(sig)
        return out

    @property
    def txid(self) -> bytes:              # excludes signatures (replacing them does not change the id)
        return h2(self.base())

    @property
    def wtxid(self) -> bytes:
        return h2(self.full())

    def sighash(self, chain_id: bytes) -> bytes:   # commits to the network and all inputs and outputs
        return h2(b"KOZANE-TX-v1" + chain_id + self.base())

    @property
    def is_coinbase(self) -> bool:
        return not self.inputs

    @classmethod
    def read(cls, r: _Reader) -> "Tx":
        version, n = r.u32(), r.u32()
        inputs = tuple((r.take(HASH_LEN), r.u32()) for _ in range(n))
        outputs = tuple((r.take(HASH_LEN), r.u64()) for _ in range(r.u32()))
        extra = r.var()
        witnesses = tuple((r.var(), r.var()) for _ in range(r.u32()))
        return cls(inputs, outputs, extra, witnesses, version)

    @classmethod
    def parse(cls, data: bytes) -> "Tx":
        r = _Reader(data)
        tx = cls.read(r)
        if r.pos != len(data):
            raise ValidationError("trailing bytes")
        return tx


@dataclass(frozen=True)
class Header:
    prev: bytes
    merkle: bytes
    time: int
    target: int
    nonce: int = 0
    version: int = 1

    def serialize(self) -> bytes:
        return (struct.pack(">I", self.version) + self.prev + self.merkle
                + struct.pack(">Q", self.time) + self.target.to_bytes(32, "big")
                + struct.pack(">Q", self.nonce))

    @property
    def id(self) -> bytes:
        return h2(self.serialize())

    @classmethod
    def read(cls, r: _Reader) -> "Header":
        version, prev, merkle = r.u32(), r.take(HASH_LEN), r.take(HASH_LEN)
        time, target, nonce = r.u64(), int.from_bytes(r.take(32), "big"), r.u64()
        return cls(prev, merkle, time, target, nonce, version)


@dataclass(frozen=True)
class Block:
    header: Header
    txs: tuple

    def size(self) -> int:
        return len(self.serialize())

    def serialize(self) -> bytes:
        return self.header.serialize() + struct.pack(">I", len(self.txs)) + b"".join(t.full() for t in self.txs)

    @classmethod
    def parse(cls, data: bytes) -> "Block":
        r = _Reader(data)
        header = Header.read(r)
        txs = tuple(Tx.read(r) for _ in range(r.u32()))
        if r.pos != len(data):
            raise ValidationError("trailing bytes")
        return cls(header, txs)


def merkle_root(txs) -> bytes:
    """Tree of wtxids (including signatures). Leaves and inner nodes use different prefixes."""
    layer = [h2(b"\x00" + t.wtxid) for t in txs] or [h2(b"")]
    while len(layer) > 1:
        if len(layer) % 2:
            layer.append(h2(b"\x02"))     # pad with a constant, not a duplicate
        layer = [h2(b"\x01" + layer[i] + layer[i + 1]) for i in range(0, len(layer), 2)]
    return layer[0]


class TxSummary(NamedTuple):
    """What a wallet needs from a confirmed transaction, without the large keys and signatures."""
    txid: bytes
    is_coinbase: bool
    inputs: tuple
    outputs: tuple


@dataclass
class _Meta:
    height: int
    work: int
    parent: bytes | None
    header: Header
    txs: tuple                          # TxSummary per transaction, kept in memory; full blocks live in Chain.blocks


@dataclass
class Chain:
    params: Params = field(default_factory=Params)
    now: callable = _time.time
    store: object = None                # where full blocks go: a dict (default) or node.FileBlocks

    def __post_init__(self):
        self.blocks = {} if self.store is None else self.store      # block id -> Block
        self.meta: dict[bytes, _Meta] = {}
        self.tip: bytes | None = None
        self.utxo: dict = {}              # (txid, index) -> (address, amount, height, coinbase?)
        # block id -> the ledger after it, for the last few blocks accepted (tip or not). A ledger is never
        # changed once it is here (each block gets its own copy), so these can be shared safely.
        self._ledgers: dict = {}

    # ----- queries -----
    @property
    def height(self) -> int:
        return self.meta[self.tip].height if self.tip else -1

    def _ancestors(self, block_id: bytes, count: int) -> list[Header]:
        """Up to count headers from block_id towards genesis (newest first). Memory only, no disk reads."""
        out = []
        while block_id is not None and len(out) < count:
            m = self.meta[block_id]
            out.append(m.header)
            block_id = m.parent
        return out

    def next_target(self, parent: bytes | None) -> int:
        """Retarget every block from recent block intervals."""
        p = self.params
        if parent is None:
            return p.max_target
        recent = self._ancestors(parent, p.retarget_window + 1)
        k = len(recent) - 1
        if k < 1:
            return p.max_target
        expected = k * p.target_spacing
        actual = recent[0].time - recent[-1].time
        actual = max(expected // 4, min(expected * 4, actual))
        average = sum(h.target for h in recent[:k]) // k
        return max(1, min(p.max_target, average * actual // expected))

    def pow_key(self, parent: bytes | None) -> bytes:
        """RandomX key. Every epoch it switches to the id of the epoch boundary block, lag blocks later (as in Monero)."""
        p = self.params
        height = 0 if parent is None else self.meta[parent].height + 1
        seed_height = (height - p.randomx_lag) // p.randomx_epoch * p.randomx_epoch
        if seed_height <= 0:
            return GENESIS_POW_KEY
        block_id = parent
        while self.meta[block_id].height > seed_height:
            block_id = self.meta[block_id].parent
        return block_id[:32]                # RandomX keys are at most 60 bytes

    def _checkpoints_passed(self, height: int) -> int:
        return sum(1 for h, _ in self.params.checkpoints if h <= height)

    def balance(self, address: bytes) -> int:
        return sum(v[1] for v in self.utxo.values() if v[0] == address)

    # ----- validation -----
    def _check_tx(self, tx: Tx, utxo: dict, height: int, verify: bool = True) -> int:
        """Validate a normal transaction, update utxo and return the fee."""
        if tx.version != 1 or not tx.outputs or len(tx.witnesses) != len(tx.inputs) or tx.extra:
            raise ValidationError("malformed transaction")
        if len(set(tx.inputs)) != len(tx.inputs):
            raise ValidationError("duplicate input")
        sighash, total_in, signed = tx.sighash(self.params.chain_id), 0, set()
        for outpoint, (pub, sig) in zip(tx.inputs, tx.witnesses):
            if outpoint not in utxo:
                raise ValidationError("missing or spent output")
            address, amount, born, coinbase = utxo[outpoint]
            if coinbase and height - born < self.params.coinbase_maturity:
                raise ValidationError("immature coinbase output")
            if pub == sig == b"":                # one signature per address per transaction
                if address not in signed:
                    raise ValidationError("invalid composite signature")
            elif address in signed:
                raise ValidationError("duplicate signature for the same address")
            elif verify and not composite.verify(address, pub, sig, sighash):
                raise ValidationError("invalid composite signature")
            signed.add(address)
            total_in += amount
        total_out = self._check_outputs(tx)
        if total_out > total_in:
            raise ValidationError("outputs exceed inputs")
        for outpoint in tx.inputs:
            del utxo[outpoint]
        self._add_outputs(tx, utxo, height)
        return total_in - total_out

    @staticmethod
    def _check_outputs(tx: Tx) -> int:
        total = 0
        for address, amount in tx.outputs:
            if len(address) != HASH_LEN or not 0 < amount < 1 << 63:
                raise ValidationError("invalid output")
            total += amount
        return total

    @staticmethod
    def _add_outputs(tx: Tx, utxo: dict, height: int) -> None:
        for i, (address, amount) in enumerate(tx.outputs):
            utxo[(tx.txid, i)] = (address, amount, height, tx.is_coinbase)

    def _apply(self, block: Block, utxo: dict, height: int, verify: bool = True) -> None:
        if not block.txs or not block.txs[0].is_coinbase:
            raise ValidationError("first transaction is not a coinbase")
        if len({t.txid for t in block.txs}) != len(block.txs):
            raise ValidationError("duplicate transaction")
        fees = 0
        for tx in block.txs[1:]:
            if tx.is_coinbase:
                raise ValidationError("multiple coinbases")
            fees += self._check_tx(tx, utxo, height, verify)
        cb = block.txs[0]
        if cb.version != 1 or cb.witnesses or cb.extra[:8] != struct.pack(">Q", height) or len(cb.extra) > 200:
            raise ValidationError("malformed coinbase")
        if self._check_outputs(cb) > self.params.reward(height) + fees:
            raise ValidationError("coinbase reward too high")
        self._add_outputs(cb, utxo, height)

    def _utxo_at(self, block_id: bytes | None) -> dict:
        """The ledger as it stands after the given block (a copy the caller may change)."""
        if block_id == self.tip:
            return dict(self.utxo)
        # A block on a side branch. Walk back to the nearest block whose ledger we still hold (forks are
        # shallow, so that is nearly always a step or two) and replay only from there. Without one, replay
        # from genesis: the same result, only slow (it used to be the only way, 0.1 s and more per side block).
        branch = []
        while block_id is not None and block_id not in self._ledgers:
            branch.append(block_id)
            block_id = self.meta[block_id].parent
        utxo = dict(self._ledgers[block_id]) if block_id is not None else {}
        for bid in reversed(branch):
            self._apply(self.blocks[bid], utxo, self.meta[bid].height, verify=False)   # validated before: no signatures
        return utxo

    def add_block(self, block: Block, verify: bool = True) -> bool:
        """Validate and store. True if it becomes the new tip. 

        verify=False is used only for blocks read back from our own blocks.dat, which we validated when we
        first received them. It skips the signature checks and, at or below the newest checkpoint, the
        RandomX hash. Every other rule still runs, and above the newest checkpoint the hash does too.
        """
        h, block_id, p = block.header, block.header.id, self.params
        if block_id in self.blocks:
            return block_id == self.tip
        parent = None if h.prev == bytes(HASH_LEN) else h.prev
        if h.version != 1:
            raise ValidationError("unknown block version")
        if parent is None and p.genesis_id and block_id != p.genesis_id:
            raise ValidationError("wrong genesis block")
        if parent is None and self.blocks:
            raise ValidationError("only one genesis block is allowed")
        if parent is not None and parent not in self.blocks:
            raise ValidationError("unknown parent block")
        if h.target != self.next_target(parent):
            raise ValidationError("wrong difficulty target")
        # Cheap checks first, the expensive RandomX hash after them.
        if parent is not None:
            past = sorted(x.time for x in self._ancestors(parent, 11))
            if h.time <= past[len(past) // 2]:
                raise ValidationError("timestamp too old")
        # The pinned genesis (checked against genesis_id above) is fixed in the code, so its time may lie ahead:
        # nodes can be installed and started before the launch. Every other block must not be too far ahead.
        pinned_genesis = parent is None and bool(p.genesis_id)
        if h.time > self.now() + p.max_future_drift and not pinned_genesis:
            raise ValidationError("timestamp too far in the future")
        if block.size() > p.max_block_bytes:
            raise ValidationError("bad merkle root or block size")
        height = 0 if parent is None else self.meta[parent].height + 1
        if dict(p.checkpoints).get(height, block_id) != block_id:
            raise ValidationError("checkpoint mismatch")
        # The RandomX hash is by far the slowest check (it was all of a node's start-up time), so it is left out
        # in exactly one case: a block read back from our own blocks.dat (verify=False) at or below the newest
        # checkpoint. We checked its proof of work when we first received it, and the checkpoint pins the chain
        # up to there by block id, so nothing below it can be swapped. Every block from the network, and every
        # block above the newest checkpoint even from our own disk, is hashed as before.
        from_disk_below_checkpoint = not verify and height <= max((c[0] for c in p.checkpoints), default=-1)
        if not from_disk_below_checkpoint and pow_hash(h.serialize(), self.pow_key(parent)) > h.target:
            raise ValidationError("insufficient proof of work")
        if h.merkle != merkle_root(block.txs):
            raise ValidationError("bad merkle root or block size")
        utxo = self._utxo_at(parent)
        self._apply(block, utxo, height, verify)

        work = (1 << 256) // (h.target + 1) + (self.meta[parent].work if parent else 0)
        self._ledgers[block_id] = utxo
        while len(self._ledgers) > LEDGERS_KEPT:
            del self._ledgers[next(iter(self._ledgers))]
        self.blocks[block_id] = block
        self.meta[block_id] = _Meta(height, work, parent, h,
                                    tuple(TxSummary(t.txid, t.is_coinbase, t.inputs, t.outputs) for t in block.txs))
        # Fork choice: passed checkpoints first, then work. Otherwise a branch that forks below a
        # checkpoint and never reaches its height could win on work alone.
        if self.tip is None or (self._checkpoints_passed(height), work) > \
                (self._checkpoints_passed(self.meta[self.tip].height), self.meta[self.tip].work):
            self.tip, self.utxo = block_id, utxo
            return True
        return False


# ---------- mining and wallet helpers ----------

def block_template(chain: Chain, miner_address: bytes | None, txs=(), when: int | None = None,
                   parent: bytes | None | str = "tip", message: bytes = b""):
    """Return the unmined header, transactions and RandomX key."""
    parent = chain.tip if parent == "tip" else parent
    height = 0 if parent is None else chain.meta[parent].height + 1
    utxo = chain._utxo_at(parent)
    fees = sum(chain._check_tx(t, utxo, height) for t in txs)
    reward = chain.params.reward(height) + fees
    if height == 0:
        message = chain.params.genesis_message
    outputs = ((miner_address, reward),) if reward else ()
    coinbase = Tx(outputs=outputs, extra=struct.pack(">Q", height) + message)
    all_txs = (coinbase, *txs)
    header = Header(prev=parent or bytes(HASH_LEN), merkle=merkle_root(all_txs),
                    time=int(chain.now()) if when is None else when,
                    target=chain.next_target(parent))
    return header, all_txs, chain.pow_key(parent)


def mine(chain: Chain, miner_address: bytes | None, txs=(), when: int | None = None,
         parent: bytes | None | str = "tip", message: bytes = b"", nonce: int = 0) -> Block:
    """Mine one block and return it (does not add it to chain)."""
    header, all_txs, key = block_template(chain, miner_address, txs, when, parent, message)
    header = replace(header, nonce=nonce)
    while pow_hash(header.serialize(), key) > header.target:
        header = replace(header, nonce=header.nonce + 1)
    return Block(header, all_txs)


def build_tx(chain: Chain, keys, to_address: bytes, amount: int, fee: int,
             change_address: bytes | None = None, utxo: dict | None = None) -> Tx:
    """Build and sign a payment from outputs owned by the addresses of keys.

    Without change_address, change goes back to the address of the first input.
    """
    by_address = {k.address: k for k in keys}
    picked, total = [], 0
    for outpoint, (address, value, born, coinbase) in sorted((chain.utxo if utxo is None else utxo).items()):
        if address in by_address and not (
                coinbase and chain.height + 1 - born < chain.params.coinbase_maturity):
            picked.append((outpoint, address))
            total += value
            if total >= amount + fee:
                break
    if total < amount + fee:
        raise ValueError("insufficient balance")
    outputs = [(to_address, amount)]
    if total > amount + fee:
        outputs.append((change_address or picked[0][1], total - amount - fee))
    tx = Tx(inputs=tuple(o for o, _ in picked), outputs=tuple(outputs))
    witnesses, done = [], set()
    for _, a in picked:
        witnesses.append((b"", b"") if a in done else (by_address[a].public, by_address[a].sign(tx.sighash(chain.params.chain_id))))
        done.add(a)
    return replace(tx, witnesses=tuple(witnesses))
