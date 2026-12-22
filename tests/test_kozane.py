import struct
from dataclasses import replace

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from kozane import composite as c
from kozane.chain import (COIN, Block, Chain, Params, Tx, ValidationError, build_tx,
                          GENESIS_POW_KEY, merkle_root, mine, pow_hash)

MSG = b"pay 5 coins"


@pytest.fixture(scope="module")
def keys():
    return [c.CompositePrivateKey.generate() for _ in range(4)]


def fresh(key):
    """Copy a key through save/restore (for tests)."""
    return c.CompositePrivateKey.from_json(key.to_json())


def parts(blob, limits):
    return c._unpack(blob, limits)


# ---------- composite signatures ----------

def test_sign_and_verify(keys):
    k = fresh(keys[0])
    sig = k.sign(MSG)
    assert c.verify(k.address, k.public, sig, MSG)
    assert not c.verify(k.address, k.public, sig, MSG + b"!")


@pytest.mark.parametrize("sid", c.REQUIRED)
def test_each_scheme_is_required(keys, sid):
    """Breaking any one scheme invalidates the whole signature."""
    k = fresh(keys[0])
    sg = parts(k.sign(MSG), c._sig_ok)
    sg[sid] = bytes([sg[sid][0] ^ 1]) + sg[sid][1:]
    assert not c.verify(k.address, k.public, c._pack(sg), MSG)


def test_three_broken_schemes_are_not_enough(keys):
    """An attacker holding 3 of the 4 secret keys (= 3 schemes broken) still cannot forge."""
    victim, attacker = fresh(keys[0]), fresh(keys[1])
    forged_msg = b"send everything to attacker"
    # assume Ed25519, RSA and ML-DSA can be signed with the victim's real keys
    stolen = parts(fresh(keys[0]).sign(forged_msg), c._sig_ok)
    # the remaining SLH-DSA part can only come from the attacker's own key
    own = parts(attacker.sign(forged_msg), c._sig_ok)
    stolen[c.SLHDSA] = own[c.SLHDSA]
    assert not c.verify(victim.address, victim.public, c._pack(stolen), forged_msg)
    # swapping the public key too no longer matches the address
    pk = parts(victim.public, c._pub_ok)
    pk[c.SLHDSA] = parts(attacker.public, c._pub_ok)[c.SLHDSA]
    assert not c.verify(victim.address, c._pack(pk), c._pack(stolen), forged_msg)


def test_signature_is_bound_to_address(keys):
    """A partial signature cannot be reused for another composite key sharing that part."""
    a, b = fresh(keys[0]), fresh(keys[1])
    pk = parts(b.public, c._pub_ok)
    pk[c.ED25519] = parts(a.public, c._pub_ok)[c.ED25519]
    mixed_pub = c._pack(pk)
    sg = parts(b.sign(MSG), c._sig_ok)
    sg[c.ED25519] = parts(a.sign(MSG), c._sig_ok)[c.ED25519]
    assert not c.verify(c.address_of(mixed_pub), mixed_pub, c._pack(sg), MSG)


def test_strict_parsing(keys):
    k = fresh(keys[0])
    sig = k.sign(MSG)
    assert not c.verify(k.address, k.public, sig + b"\x00", MSG)
    assert not c.verify(k.address, k.public, sig[:-1], MSG)
    assert not c.verify(k.address, k.public + b"\x00", sig, MSG)
    assert not c.verify(k.address, b"", b"", MSG)


def test_weak_rsa_key_rejected(keys):
    """Non-standard RSA sizes such as 2048 are rejected even with a valid signature."""
    k = fresh(keys[0])
    weak = rsa.generate_private_key(65537, 2048)
    pk = parts(k.public, c._pub_ok)
    pk[c.RSA3072] = weak.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    pub = c._pack(pk)
    address = c.address_of(pub)
    sg = parts(k.sign(MSG), c._sig_ok)
    # re-sign every scheme correctly for the new address
    m = {sid: c._bound_message(sid, address, MSG) for sid in c.REQUIRED}
    sg[c.ED25519] = k._ed.sign(m[c.ED25519])
    sg[c.MLDSA65] = k._mldsa.sign(m[c.MLDSA65])
    sg[c.SLHDSA] = c._slh_sign(k._slh[0], m[c.SLHDSA])
    sg[c.RSA3072] = weak.sign(m[c.RSA3072], c._PSS, hashes.SHA256()) + bytes(128)
    assert not c.verify(address, pub, c._pack(sg), MSG)


def test_key_signs_many_messages(keys):
    """With SLH-DSA an address can sign many times. Signatures cannot be reused for other messages."""
    k = fresh(keys[0])
    s1, s2 = k.sign(MSG), k.sign(b"another message")
    assert c.verify(k.address, k.public, s1, MSG)
    assert c.verify(k.address, k.public, s2, b"another message")
    assert not c.verify(k.address, k.public, s2, MSG)


def test_key_roundtrip_and_address_format(keys):
    k = fresh(keys[0])
    again = c.CompositePrivateKey.from_json(k.to_json())
    assert again.public == k.public and len(k.address) == 64
    text = c.format_address(k.address)
    assert c.parse_address(text) == k.address
    with pytest.raises(ValueError):
        c.parse_address(text[:-1] + ("0" if text[-1] != "0" else "1"))


# ---------- chain ----------

T0 = 1_800_000_000
P = Params(target_spacing=60, coinbase_maturity=2, max_target=(1 << 256) - 1 >> 3)


def new_chain(blocks, miner):
    chain = Chain(P, now=lambda: T0 + 10_000_000)
    for i in range(blocks + 1):
        assert chain.add_block(mine(chain, miner, when=T0 + 60 * i))
    return chain


def next_time(chain):
    return chain.blocks[chain.tip].header.time + 60


def test_no_premine(keys):
    chain = new_chain(0, keys[0].address)
    assert chain.height == 0 and chain.utxo == {}
    # a genesis with outputs is rejected
    other = Chain(P, now=lambda: T0 + 10)
    cb = Tx(outputs=((keys[0].address, 1),), extra=struct.pack(">Q", 0))
    block = mine(other, None, when=T0)
    header = replace(block.header, merkle=merkle_root((cb,)), nonce=0)
    while pow_hash(header.serialize()) > header.target:
        header = replace(header, nonce=header.nonce + 1)
    with pytest.raises(ValidationError, match="reward"):
        other.add_block(Block(header, (cb,)))


def test_mining_reward_and_transfer(keys):
    miner, bob, change = fresh(keys[0]), keys[1], keys[2]
    chain = new_chain(3, miner.address)
    assert chain.balance(miner.address) == 150 * COIN
    tx = build_tx(chain, [miner], bob.address, 70 * COIN, COIN, change.address)
    assert chain.add_block(mine(chain, keys[3].address, [tx], when=next_time(chain)))
    assert chain.balance(bob.address) == 70 * COIN
    assert chain.balance(change.address) == 29 * COIN
    assert chain.balance(keys[3].address) == 51 * COIN      # reward + fee


def test_address_reuse_and_default_change(keys):
    """Default change returns to the sender, and the same address can pay again."""
    alice, bob = keys[1], keys[2]
    chain = new_chain(3, keys[0].address)
    tx = build_tx(chain, [keys[0]], alice.address, 100 * COIN, 0)
    assert chain.add_block(mine(chain, keys[3].address, [tx], when=next_time(chain)))
    for _ in range(2):
        tx = build_tx(chain, [alice], bob.address, 10 * COIN, COIN)
        assert chain.add_block(mine(chain, keys[3].address, [tx], when=next_time(chain)))
    assert chain.balance(bob.address) == 20 * COIN
    assert chain.balance(alice.address) == 78 * COIN


def test_witness_once_per_address(keys):
    """Several inputs of one address need one signature. An unsigned first input or a repeated signature is rejected."""
    miner = keys[0]
    chain = new_chain(3, miner.address)
    tx = build_tx(chain, [miner], keys[1].address, 70 * COIN, COIN)     # spends two 50-coin outputs
    assert len(tx.inputs) == 2 and tx.witnesses[1] == (b"", b"")
    assert len(tx.full()) < 25_000                                      # used to be ~45 KB
    no_first = replace(tx, witnesses=(tx.witnesses[1], tx.witnesses[0]))
    twice = replace(tx, witnesses=(tx.witnesses[0], tx.witnesses[0]))
    for bad in (no_first, twice):
        with pytest.raises(ValidationError, match="signature"):
            mine(chain, keys[3].address, [bad], when=next_time(chain))
    assert chain.add_block(mine(chain, keys[3].address, [tx], when=next_time(chain)))


def test_checkpoint_mismatch_rejected(keys):
    real = new_chain(1, keys[0].address)
    h1 = next(b for b, m in real.meta.items() if m.height == 1)
    chain = Chain(replace(P, checkpoints=((1, h1),)), now=lambda: T0 + 10_000_000)
    chain.add_block(real.blocks[next(b for b, m in real.meta.items() if m.height == 0)])
    with pytest.raises(ValidationError, match="checkpoint"):
        chain.add_block(mine(chain, keys[1].address, when=T0 + 60))     # a different block at height 1
    assert chain.add_block(real.blocks[h1])


def _no_pow(chain, miner, when, parent="tip"):
    """A block that is right in every way except that its hash does not meet the target."""
    good = mine(chain, miner, when=when, parent=parent)
    nonce = good.header.nonce
    while pow_hash(replace(good.header, nonce=nonce).serialize()) <= good.header.target:
        nonce += 1
    return Block(replace(good.header, nonce=nonce), good.txs)


def test_checkpoint_spares_the_hash_only_for_our_own_disk_below_it(keys, monkeypatch):
    """Reading our own blocks.dat back (verify=False) leaves out the RandomX hash at or below the newest
    checkpoint, which is what made a node slow to start. Nothing else is let through by it: a block from the
    network is hashed whatever its height, a block above the checkpoint is hashed even from disk, and a
    block without proof of work slipped into the file below the checkpoint cannot take the chain over."""
    import kozane.chain as chain_mod
    real = new_chain(4, keys[0].address)
    by_height = {m.height: b for b, m in real.meta.items()}
    pinned = replace(P, checkpoints=((2, by_height[2]),))
    hashed, real_hash = [], chain_mod.pow_hash
    monkeypatch.setattr(chain_mod, "pow_hash", lambda *a: (hashed.append(1), real_hash(*a))[1])

    disk = Chain(pinned, now=lambda: T0 + 10_000_000)             # as when a node starts
    for h in range(5):
        disk.add_block(real.blocks[by_height[h]], verify=False)
    assert len(hashed) == 2                                       # only heights 3 and 4, above the checkpoint
    assert disk.tip == real.tip and disk.utxo == real.utxo        # and the state is the same

    with pytest.raises(ValidationError, match="proof of work"):  # above the checkpoint: hashed even from disk
        disk.add_block(_no_pow(disk, keys[1].address, next_time(disk)), verify=False)

    net = Chain(pinned, now=lambda: T0 + 10_000_000)              # from the network: hashed below it too
    net.add_block(real.blocks[by_height[0]])
    with pytest.raises(ValidationError, match="proof of work"):
        net.add_block(_no_pow(net, keys[1].address, T0 + 60))

    forged = Chain(pinned, now=lambda: T0 + 10_000_000)           # a file someone has added blocks to
    forged.add_block(real.blocks[by_height[0]], verify=False)
    fake1 = _no_pow(forged, keys[1].address, T0 + 60)
    forged.add_block(fake1, verify=False)                         # taken as a side block, but it leads nowhere:
    with pytest.raises(ValidationError, match="checkpoint"):      # its branch cannot pass the checkpoint
        forged.add_block(_no_pow(forged, keys[1].address, T0 + 120, parent=fake1.header.id), verify=False)
    for h in range(1, 5):
        forged.add_block(real.blocks[by_height[h]], verify=False)
    assert forged.tip == real.tip and forged.utxo == real.utxo    # the real chain is the one it ends up on


def test_mainnet_ships_a_checkpoint():
    """A release must not silently lose the mainnet checkpoints."""
    from kozane.chain import NETWORKS
    cps = NETWORKS["main"].checkpoints
    assert cps, "mainnet has no checkpoint"
    assert cps == tuple(sorted(cps)), "checkpoints must be in order of height"
    for height, block_id in cps:
        assert height > 0 and len(block_id) == 64
    assert {550, 2000} <= {height for height, _ in cps}, "an earlier checkpoint was dropped"


def test_immature_coinbase_rejected(keys):
    miner = fresh(keys[0])
    chain = new_chain(1, miner.address)
    outpoint = next(iter(chain.utxo))
    tx = Tx(inputs=(outpoint,), outputs=((keys[1].address, 50 * COIN),))
    tx = replace(tx, witnesses=((miner.public, miner.sign(tx.sighash(chain.params.chain_id))),))
    with pytest.raises(ValidationError, match="immature"):
        mine(chain, keys[3].address, [tx], when=next_time(chain))


def test_double_spend_and_overspend_rejected(keys):
    miner = fresh(keys[0])
    chain = new_chain(3, miner.address)
    tx = build_tx(chain, [miner], keys[1].address, 100 * COIN, 0)
    with pytest.raises(ValidationError, match="missing or spent"):
        mine(chain, keys[3].address, [tx, replace(tx, outputs=((keys[2].address, 100 * COIN),))],
             when=next_time(chain))
    big = replace(tx, outputs=((keys[1].address, 101 * COIN),))
    big = replace(big, witnesses=((miner.public, miner.sign(big.sighash(chain.params.chain_id))),)
                  + ((b"", b""),) * (len(big.inputs) - 1))
    with pytest.raises(ValidationError, match="exceed"):
        mine(chain, keys[3].address, [big], when=next_time(chain))


def test_stolen_output_rejected(keys):
    """Spending someone else's output with your own key is rejected. Rewriting outputs is invalid too."""
    miner, thief = fresh(keys[0]), fresh(keys[1])
    chain = new_chain(3, miner.address)
    outpoint = min(chain.utxo, key=lambda o: chain.utxo[o][2])    # oldest (spendable) output
    tx = Tx(inputs=(outpoint,), outputs=((thief.address, 50 * COIN),))
    stolen = replace(tx, witnesses=((thief.public, thief.sign(tx.sighash(chain.params.chain_id))),))
    with pytest.raises(ValidationError, match="composite signature"):
        mine(chain, keys[3].address, [stolen], when=next_time(chain))
    honest = build_tx(chain, [miner], keys[2].address, 100 * COIN, 0)
    redirected = replace(honest, outputs=((thief.address, 100 * COIN),))
    with pytest.raises(ValidationError, match="composite signature"):
        mine(chain, keys[3].address, [redirected], when=next_time(chain))


def test_bad_pow_target_and_time_rejected(keys):
    chain = new_chain(2, keys[0].address)
    good = mine(chain, keys[0].address, when=next_time(chain))
    nonce = good.header.nonce
    while pow_hash(replace(good.header, nonce=nonce).serialize()) <= good.header.target:
        nonce += 1
    with pytest.raises(ValidationError, match="proof of work"):
        chain.add_block(Block(replace(good.header, nonce=nonce), good.txs))
    with pytest.raises(ValidationError, match="difficulty"):
        chain.add_block(Block(replace(good.header, target=P.max_target // 2 + 7), good.txs))
    with pytest.raises(ValidationError, match="too old"):
        chain.add_block(mine(chain, keys[0].address, when=T0))
    with pytest.raises(ValidationError, match="future"):
        chain.add_block(mine(chain, keys[0].address, when=T0 + 20_000_000))
    with pytest.raises(ValidationError, match="merkle"):
        chain.add_block(Block(good.header, good.txs + (Tx(extra=b"x"),)))


def test_randomx_key_rotates_and_wrong_key_rejected(keys):
    """The RandomX key switches to a past block id every epoch. Blocks mined with the old key are rejected."""
    q = replace(P, randomx_epoch=4, randomx_lag=1)
    chain = Chain(q, now=lambda: T0 + 10_000_000)
    for i in range(5):                                   # heights 0-4
        chain.add_block(mine(chain, keys[0].address, when=T0 + 60 * i))
        if i == 3:                                       # next height 4: (4-1)//4*4 = 0, still the genesis key
            assert chain.pow_key(chain.tip) == GENESIS_POW_KEY
    seed = chain.tip[:32]
    assert chain.pow_key(chain.tip) == seed              # from height 5 the key is (the first 32 bytes of) block 4's id
    assert len(seed) <= 60                               # RandomX spec: keys are at most 60 bytes
    good = mine(chain, keys[0].address, when=next_time(chain))
    nonce = good.header.nonce
    while not (pow_hash(replace(good.header, nonce=nonce).serialize()) <= good.header.target
               < pow_hash(replace(good.header, nonce=nonce).serialize(), seed)):
        nonce += 1
    with pytest.raises(ValidationError, match="proof of work"):
        chain.add_block(Block(replace(good.header, nonce=nonce), good.txs))


def test_difficulty_adjusts_every_block(keys):
    fast = Chain(P, now=lambda: T0 + 10_000_000)
    slow = Chain(P, now=lambda: T0 + 10_000_000)
    for i in range(8):
        fast.add_block(mine(fast, keys[0].address, when=T0 + 20 * i))    # 3x faster than target
        slow.add_block(mine(slow, keys[0].address, when=T0 + 180 * i))   # 1/3 of target speed
    assert fast.next_target(fast.tip) < P.max_target // 2    # gets harder
    assert slow.next_target(slow.tip) == P.max_target        # capped at the maximum


def test_reorg_to_heavier_branch(keys):
    a, b = keys[0].address, keys[1].address
    chain = new_chain(2, a)
    fork_point = chain.tip
    assert chain.add_block(mine(chain, a, when=next_time(chain)))
    assert chain.balance(a) == 150 * COIN
    t = chain.blocks[fork_point].header.time
    side1 = mine(chain, b, when=t + 20, parent=fork_point)
    assert not chain.add_block(side1)                     # equal height: no switch
    side2 = mine(chain, b, when=t + 40, parent=side1.header.id)
    assert chain.add_block(side2)                         # more work: switch
    assert chain.balance(a) == 100 * COIN and chain.balance(b) == 100 * COIN


def test_side_branch_ledger_is_its_own_whether_remembered_or_replayed(keys):
    """A block on a side branch is checked against that branch's ledger, not the tip's. The ledger comes from
    a few remembered ones (so that a fork does not cost a replay from genesis each time), and must be exactly
    what the full replay gives. A side block that spends a coin existing only on the main branch is refused."""
    a, b = keys[0], keys[1]
    chain = new_chain(3, a.address)                              # coinbase_maturity is 2
    fork_point = chain.tip
    main1 = mine(chain, a.address, when=next_time(chain))
    assert chain.add_block(main1)
    t = chain.blocks[fork_point].header.time
    side1 = mine(chain, b.address, when=t + 20, parent=fork_point)
    assert not chain.add_block(side1)
    pay = build_tx(chain, [a], b.address, COIN, COIN)            # spends from the main branch's ledger...
    main_only = next(o for o in chain.utxo if o[0] == main1.txs[0].txid)

    remembered = chain._utxo_at(side1.header.id)
    chain._ledgers.clear()                                       # nothing remembered: the full replay
    replayed = chain._utxo_at(side1.header.id)
    assert remembered == replayed
    assert main_only not in replayed and any(v[0] == b.address for v in replayed.values())

    for forget in (False, True):                                 # the same answer both ways
        if forget:
            chain._ledgers.clear()
        ghost = replace(pay, inputs=(main_only,))                # a coin that exists only on the main branch
        with pytest.raises(ValidationError):
            mine(chain, b.address, [ghost], when=t + 40, parent=side1.header.id)
    side2 = mine(chain, b.address, when=t + 40, parent=side1.header.id)
    assert chain.add_block(side2)                                # the honest side branch still wins on work
    assert chain.balance(b.address) == 100 * COIN


def test_remembered_ledgers_stay_few(keys):
    from kozane.chain import LEDGERS_KEPT
    chain = new_chain(LEDGERS_KEPT + 5, keys[0].address)
    assert len(chain._ledgers) == LEDGERS_KEPT and chain.tip in chain._ledgers


def test_launch_timing_genesis_ahead_of_the_clock():
    """Launch: genesis_time = start + max_future_drift. Nodes may start before the launch (the pinned
    genesis may lie ahead), but no block, not even one with a doctored time, is valid before the start."""
    start = T0 + 100_000
    drift = P.max_future_drift
    gp = replace(P, genesis_time=start + drift, genesis_message=b"launch test")
    clock = {"now": start - 5 * 3600}                     # five hours before the launch
    g = mine(Chain(gp, now=lambda: clock["now"] + 10**9), None, when=gp.genesis_time, parent=None)
    pinned = replace(gp, genesis_id=g.header.id)

    with pytest.raises(ValidationError, match="future"):   # an unpinned genesis gets no exemption
        Chain(gp, now=lambda: clock["now"]).add_block(g)
    chain = Chain(pinned, now=lambda: clock["now"])
    assert chain.add_block(g)                              # pinned: accepted hours before the launch

    early = mine(chain, b"\x01" * 64, when=gp.genesis_time + 1)   # the earliest valid time
    clock["now"] = start - 1                               # one second before the start: still refused
    with pytest.raises(ValidationError, match="future"):
        chain.add_block(early)
    with pytest.raises(ValidationError, match="too old"):  # and it cannot claim an earlier time either
        chain.add_block(mine(chain, b"\x01" * 64, when=gp.genesis_time))
    clock["now"] = start + 1                               # from the start on it is valid
    assert chain.add_block(early)
