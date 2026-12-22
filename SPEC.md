# KOZANE Specification v0.1

English | [日本語](SPEC.ja.md)

Specification of a proof-of-work cryptocurrency that layers four independent signature schemes.

## 1. Principles

- Every transaction signature requires four schemes from different mathematical families (AND composition). A forgery requires breaking all four.
- No premine, no developer reward, no treasury. The genesis block cannot have outputs.
- Public-key cryptography is used only for transaction signatures. Consensus is PoW (hash functions only).

## 2. Composite signatures

| ID | Scheme | Family | Public key | Signature |
|---|---|---|---|---|
| 1 | Ed25519 | elliptic curves | 32 B | 64 B |
| 2 | RSA-3072-PSS (SHA-256, e=65537) | integer factorization | 422 B | 384 B |
| 3 | ML-DSA-65 (FIPS 204) | lattices | 1,952 B | 3,309 B |
| 4 | SLH-DSA-SHA2-192s (FIPS 205) | hash functions only | 48 B | 16,224 B |
| | Total (measured) | | 2,475 B | 20,002 B |

- **Hash `H2(x)`** = SHA-256(x) ‖ SHA3-256(x) (64 bytes). Used for addresses, transaction IDs and block IDs.
- **Composite public key** = `version(1) ‖ [ID(1) ‖ length(4) ‖ key]×4`, in ascending ID order.
- **Address** = `H2(composite public key)`. Written as `kz1` + hex + 4-byte checksum.
- **Message signed by each scheme** = `"KOZANE-SIG-v1" ‖ ID ‖ address ‖ length(8) ‖ message`.
  Because it includes the scheme ID and the address (= hash of all public keys), a partial signature cannot be reused with another set of keys.
- **Verification** succeeds only if all of the following hold:
  1. `H2(composite public key)` equals the address.
  2. Public keys and signatures appear in the required order and lengths, with no trailing bytes.
  3. The RSA key is exactly 3072 bits with e=65537.
  4. All four signatures are valid.
- The secret of each scheme is generated from independent randomness.

### About scheme 4

- SLH-DSA is implemented with liboqs. It can sign any number of times, so addresses may be reused.
- If no change address is given, the wallet sends change back to the address of the first input.
- Signing takes about 0.5 seconds (sender only). Verification is fast.

## 3. Transactions

- UTXO model. `inputs[(txid, index)]`, `outputs[(address, amount)]`, `witnesses[(composite public key, composite signature)]` (one per input).
- When several inputs belong to the same address, only the first one carries a signature. Later witnesses for that address are empty (zero-length public key and signature). A transaction is invalid if an empty witness comes first for an address, or if an address is signed twice.
- The transaction ID is `H2` of the transaction without signatures. Replacing signatures does not change the ID.
- The signed message is `H2("KOZANE-TX-v1" ‖ chain_id ‖ transaction without signatures)`, committing to the network and all inputs and outputs. `chain_id = H2("KOZANE-NET" ‖ genesis message)`, so a signature made on test cannot be replayed on main.
- Transaction version must be 1. The RSA public key must be the canonical 422-byte SubjectPublicKeyInfo DER (rsaEncryption).
- Units: the coin is **KOZN**; the smallest unit is the **ito** (糸, the thread that laces kozane plates). 1 KOZN = 10^8 ito.

## 4. Blocks and consensus

| Item | Value |
|---|---|
| Target block interval | 120 seconds |
| Difficulty adjustment | Every block. Average target of the last 30 blocks × actual time ÷ expected time (clamped to 4× and 1/4) |
| Reward | 50 coins, halving every 1,050,000 blocks (about 4 years). About 105 million coins in total |
| Genesis | Reward 0, no outputs. Main embeds the height and hash of a Bitcoin block from just before the launch (proof that nobody could have built it earlier) |
| Coinbase maturity | Spendable after 100 blocks |
| Block size limit | 8 MB |
| Block version | Must be 1. Block size counts every serialized byte |
| Timestamp rules | Later than the median of the last 11 blocks, at most 10 minutes ahead of current time (shorter than the 1-hour difficulty window; regtest allows 2 hours) |
| Fork choice | The branch that has passed more checkpoints wins; between equals, the most cumulative work. A heavier branch that forks below a checkpoint and stays below its height can therefore never replace the checkpointed chain |
| Checkpoints | Each release embeds `(height, block ID)` pairs. Any other block at that height is rejected (51% attack protection) |
| Merkle root | Tree of transaction hashes including signatures (leaves and inner nodes use different prefixes) |
| PoW function | RandomX v2 (2.0.1). Standard configuration except the salt, changed to `"KOZANE-RandomX\x01"`. Test vectors: key `"test key 000"`, input `"This is a test"` → `26fafcfc…de68f9c7`; key `"KOZANE-RandomX-genesis-key"`, input 32 zero bytes → `181425d8…195214cc` (full values in `tests/test_hardening.py`) |
| Mining modes | Light mode (the default, about 256 MB) recomputes each dataset item as it is needed. Fast mode keeps the whole 2 GB dataset in memory (`RANDOMX_FLAG_FULL_MEM`), needs about 2.3 GB while it is being built, and is several times faster, up to about ten times. **Both produce exactly the same hash values**, so the choice is local to a miner and is not part of consensus. The desktop app starts in light mode every time and never stores the choice; if the dataset cannot be allocated, mining carries on in light mode |
| RandomX key | For a block at height h: the first 32 bytes of the ID of the block at height `(h-64)//2048*2048` (RandomX accepts keys of at most 60 bytes). If that is 0 or less, the fixed value `"KOZANE-RandomX-genesis-key"` |

## 4-2. Network and node

| Item | Details |
|---|---|
| Networks | `main` (production; started 2026-12-12 09:00 UTC = 18:00 JST), `test` (public testing), `regtest` (local testing, trivial difficulty) |
| Genesis | No outputs, fixed time, nonce found in advance and stored in the settings. Everyone builds the same block. Its ID is pinned in the settings and any other genesis is rejected (main is pinned too). Main sets the genesis time to the announced start plus the 10-minute future limit: since a block must be newer than its parent's median time and at most 10 minutes ahead of the clock, nobody can mine before the start. The pinned genesis itself is exempt from the future limit, so nodes can be started before the launch |
| Default ports | main 9333 / test 19333 / regtest 29333 |
| Transport | HTTP. `GET /info` `GET /ids?from=HEIGHT` `GET /block/ID` `GET /blocks?from=HEIGHT` (up to 500 blocks of our best chain from that height, as length-prefixed records; one request instead of one per block, which is what a node catching up spends its time on. A node that does not answer it is simply asked block by block) `GET /mempool` `GET /tx/ID` `GET /balance/ADDRESS` `POST /block` `POST /tx` `POST /send` (from 127.0.0.1 only, with the `X-Kozane-Token` header matching `rpc.token` in the data folder, written at each start; a web page in a local browser cannot read it) |
| Limits | Request bodies and responses up to 10 MB. 10 seconds without data and 30 seconds for a whole request, in both directions. 128 concurrent requests, 8 per IP. Outgoing relay uses 8 threads with a queue of 256 (overflow is dropped; peers catch up by sync). One peer gets at most 120 seconds of the sync loop per round. Mempool up to 32 MB. HTTP redirects are not followed |
| Propagation | New blocks and transactions are POSTed to every known peer. The answer to `POST /block` is `{"new": true\|false}`, and when the parent is unknown it also carries `{"need": "PARENT ID"}`: the sender then sends that parent instead, walking back through its own chain at most 50 blocks, and pushes the children again once one lands. A sender only follows `need` when it names the parent of the block it just sent, so a peer cannot steer the walk anywhere else. This is how a node nobody can reach gets its branch out after a push failed. Every few seconds a node also checks peers' tips and fetches blocks it does not have, page by page (500 ids) up to the end of the peer's chain. When it is on the peer's tip it also fetches the waiting transactions it does not have (`/mempool` lists up to 1,000 ids; up to 50 are fetched from one peer per round), so a node that nobody can reach still learns of them. A fetched transaction is checked exactly like a POSTed one |
| Peer discovery | Peers given at startup and the peers they know. Peers that announce themselves with the `X-Kozane-Port` header are remembered too (up to 32). Peers learned from the network must be public IPv4 addresses, at most 2 per IP (regtest allows local addresses). At most 4 peers are learned from one answer, and a learned peer is dropped after 3 failed syncs in a row. Peers given at startup are never dropped |
| Storage | Received blocks are appended to `blocks.dat` and re-read at startup, one at a time. Memory holds only headers, small transaction summaries (ids, inputs, outputs) and each block's position in the file; full blocks are read from the file when needed. On reading, every rule is checked again except two: signatures, and the RandomX hash of blocks at or below the newest checkpoint (both were verified when the block first arrived; the checkpoint pins the chain up to its height by block id; and anyone who can write this file can also replace the wallet and the program). Above the newest checkpoint the hash is recomputed. That hash was nearly all of a node's start-up time. A half-written last record is cut off. The data folder is 0700 and the wallet 0600 from creation |
| Logs and status | Each node writes `node.log` in its data folder (rotated, 5 MB × 4). Trouble caused by other nodes is logged as a warning, anything unexpected as an error. `/info` also reports the tip's time, memory use and the warning and error counts, for monitoring |
| Mempool | In addition to consensus rules, only accepts transactions paying at least 1 ito per byte (node policy). When building a block, a transaction that does not fit is skipped together with everything that spends it |
| Wallet | One composite key per node (`node.wallet.json`). With a passphrase it is encrypted with scrypt (N=2^17, r=8, p=1) + AES-256-GCM; the KDF parameters and salt are bound to the ciphertext as AAD, and only the parameter sets this software has written (N=2^15 or 2^17, r=8, p=1) are accepted when reading. Required on main, optional on test/regtest with `--encrypt`. The passphrase comes from a prompt or the `KOZANE_PASSPHRASE` environment variable |

## 5. Verified properties (87 tests)

- Breaking the signature of any one scheme makes the whole signature invalid.
- An attacker holding the secret keys of 3 of the 4 schemes still cannot forge.
- Reused partial signatures, trailing bytes and non-standard RSA key sizes are rejected.
- A genesis block with outputs (a premine) is rejected.
- Double spends, excessive outputs, spending others' outputs, rewritten outputs and immature coinbase spends are rejected.
- The RandomX key switches as specified, and blocks mined with an old key are rejected.
- Fast mode and light mode produce the same hash for the same input, and a block found in fast mode is accepted by a node running in light mode. If the dataset cannot be allocated, mining falls back to light mode and carries on.
- Insufficient PoW, wrong difficulty, invalid timestamps and wrong merkle roots are rejected.
- The same address can sign and send any number of times.
- Several inputs of one address need only one signature; misuse of empty witnesses and repeated signatures are rejected.
- Blocks that contradict a checkpoint are rejected.
- Leaving out the hash below the newest checkpoint applies only to blocks read back from the node's own file: a block from the network is hashed at any height, a block above the checkpoint is hashed even from the file, and a block without proof of work added to the file below the checkpoint cannot take the chain over.
- Fast blocks raise the difficulty. Nodes switch to the branch with more work.
- A block on a side branch is checked against that branch's own ledger. The ledger is rebuilt from a few remembered recent ones and is identical to a full replay from genesis; a side block spending a coin that exists only on the main branch is rejected.
- Three nodes sync and a payment reaches all of them. A restarted node returns to the same state.
- When two miners fork the chain, they converge on the same branch.
- Malformed blocks and transactions, and transactions with too low a fee, are rejected.
- A page of blocks fetched in one request is checked exactly like a singly fetched block: a changed block and a block that was not asked for are both dropped, and a peer that does not answer `/blocks` is asked block by block instead.
- An encrypted wallet cannot be opened with a wrong passphrase, without a passphrase, or after tampering.
- A short, heavier fork below a checkpoint does not replace the checkpointed chain. Signatures for another network, blocks too far in the future, unknown versions, a wrong genesis and odd RSA key encodings are rejected (`tests/test_hardening.py`).
- `/send` without the token, negative `Content-Length`, hostile sync answers, private or repeated peer IPs and oversized mempool transactions do not cause spending, hangs or crashes.
- A peer that answers one byte at a time is cut off, one IP cannot hold every connection, one answer cannot fill the peer list, dead peers are dropped, and a transaction is never mined without the transaction it spends.

## 6. Not yet implemented / open issues

Done: SLH-DSA, RandomX v2, P2P, mempool and storage (minimal), witness size reduction, minimum fee (1 ito per byte), wallet encryption.

1. **Future reimplementation.** KOZANE launches as Python. If usage grows, a reimplementation in another language will be considered; it must match this SPEC and the tests exactly.
2. **Wallet.** Seed-based key derivation and multiple addresses. Currently one key per node.
4. **Node scale.** Full blocks stay on disk, but the UTXO set and per-block summaries are kept in memory. Every branch switch recomputes the UTXO set from genesis (signatures skipped).
   Not enough for exchanges or large numbers of users.
5. **Network robustness.** Basic limits exist (section 4-2) but there is no peer scoring or rotation, so eclipse attacks are only mitigated by the seed peers and the limits on learned peers.
7. **Single point of failure for keys.** The four secret keys live in one wallet file and one process. Layering protects against a broken *algorithm*, not against theft of the wallet file or a compromised machine.
8. **Adding or retiring a scheme.** Composite keys start with a version byte. A future scheme is added as a new version (e.g. version 2 = the four current schemes plus a new one) through a **hard fork**: current nodes reject unknown key versions, so every node must upgrade before an announced activation height. After that, nodes accept both versions, users move their coins to version-2 addresses, and a later release can stop accepting spends from version 1.
9. **Memory exhaustion by miners.** Because of item 4, a miner can fill blocks to grow every node's memory. The cost is real mining work in proportion to the attacker's hashrate. Mitigated: block bodies (keys and signatures, most of the size) now stay on disk. Remaining: the UTXO set is in memory (node change, no consensus change).

## 7. Usage

Requires Python 3.11+, `cryptography` 45+ (with ML-DSA; tested with 51.0.1), `liboqs-python` (tested with 0.16.0.2)
and liboqs itself (0.16.0). liboqs is built into `.venv/oqs` with only SLH-DSA-192s enabled.

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
git clone --depth 1 --branch 0.16.0 https://github.com/open-quantum-safe/liboqs /tmp/liboqs
cmake -S /tmp/liboqs -B /tmp/liboqs/build -DOQS_USE_OPENSSL=OFF -DBUILD_SHARED_LIBS=ON \
  -DOQS_BUILD_ONLY_LIB=ON -DOQS_MINIMAL_BUILD="SIG_slh_dsa_pure_sha2_192s" -DCMAKE_INSTALL_PREFIX=$PWD/.venv/oqs
cmake --build /tmp/liboqs/build -j && cmake --install /tmp/liboqs/build
git clone --branch v2.0.1 https://github.com/tevador/RandomX /tmp/RandomX
sed -i 's|"RandomX\\x03"|"KOZANE-RandomX\\x01"|' /tmp/RandomX/src/configuration.h   # custom salt
cmake -S /tmp/RandomX -B /tmp/RandomX/build -DBUILD_SHARED_LIBS=ON -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX=$PWD/.venv/randomx
cmake --build /tmp/RandomX/build -j && cmake --install /tmp/RandomX/build
source .venv/bin/activate
```

```
python3 demo.py           # key generation -> mining -> payment -> forgery rejected
python3 -m pytest -q      # tests

python3 -m kozane node --net test --mine                 # start a node and mine (data in .kozane-test/)
python3 -m kozane node --net test --peer HOST:19333      # connect to another node
python3 -m kozane info --net test                        # status
python3 -m kozane balance --net test                     # own balance
python3 -m kozane send kz1... 1.5 --net test             # send coins
```

- `kozane/composite.py` composite signatures
- `kozane/chain.py` transactions, blocks, validation, mining
- `kozane/node.py` node (storage, mempool, networking, mining, wallet)
- `kozane/__main__.py` command line
- `kozane/randomx.py` RandomX v2 bindings (light mode, about 60 hashes/s per thread)
- `kozane/wallet.py` wallet encryption
- `tests/` tests
