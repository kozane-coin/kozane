"""Demo: key generation -> mining -> payment -> forgery rejected.  Run: python3 demo.py"""
import time
from dataclasses import replace

from kozane import composite as c
from kozane.chain import COIN, Chain, Params, ValidationError, build_tx, mine


def main():
    t = time.time()
    alice, bob, change, thief = (c.CompositePrivateKey.generate() for _ in range(4))
    print(f"generated 4 keys: {time.time() - t:.1f} s")
    print("Alice's address:", c.format_address(alice.address)[:40] + "...")

    sig = c.CompositePrivateKey.from_json(alice.to_json()).sign(b"demo")
    pub_parts, sig_parts = c._unpack(alice.public, c._pub_ok), c._unpack(sig, c._sig_ok)
    print("\nsizes per scheme (bytes)")
    for sid in c.REQUIRED:
        print(f"  {c.NAMES[sid]:<15} pubkey {len(pub_parts[sid]):>5}  sig {len(sig_parts[sid]):>6}")
    print(f"  {'total':<15} pubkey {len(alice.public):>5}  sig {len(sig):>6}")

    # easy difficulty and quickly spendable coinbase for the demo
    start = 1_800_000_000
    chain = Chain(Params(coinbase_maturity=2, max_target=(1 << 256) - 1 >> 4),
                  now=lambda: start + 10 ** 6)
    for i in range(4):
        chain.add_block(mine(chain, alice.address, when=start + 120 * i))
    print(f"\nmined up to height {chain.height}. genesis has 0 outputs (no premine)")
    print(f"Alice's balance: {chain.balance(alice.address) / COIN} coins")

    tx = build_tx(chain, [alice], bob.address, 70 * COIN, COIN, change.address)
    t = time.time()
    chain.add_block(mine(chain, alice.address, [tx], when=start + 120 * 4))
    print(f"\nAlice -> Bob 70 coins (fee 1): tx {len(tx.full()):,} bytes, "
          f"validation and mining {time.time() - t:.2f} s")
    print(f"Bob's balance: {chain.balance(bob.address) / COIN} coins, "
          f"change: {chain.balance(change.address) / COIN} coins")

    forged = replace(tx, inputs=(next(o for o, v in chain.utxo.items() if v[0] == bob.address),),
                     outputs=((thief.address, 70 * COIN),))
    forged = replace(forged, witnesses=((thief.public, thief.sign(forged.sighash(chain.params.chain_id))),))
    try:
        mine(chain, thief.address, [forged], when=start + 120 * 5)
    except ValidationError as e:
        print(f"\na thief tried to spend Bob's output -> rejected: {e}")


if __name__ == "__main__":
    main()
