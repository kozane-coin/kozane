# KOZANE

English | [日本語](README.ja.md)

**A proof-of-work cryptocurrency that layers four independent signature schemes.**

> ### An "AI-resistant" cryptocurrency
> Rapid progress in AI may make cryptanalysis advance much faster than expected.
> KOZANE aims to be **a cryptocurrency with strong resistance to AI-driven cryptanalysis**.
> It layers four signature schemes, each built on a different kind of mathematics, and is designed so that its signatures cannot be forged even if up to three of them are broken.

The name comes from *kozane*, the small plates of Japanese armor. One plate is small, but hundreds of them laced together stop arrows.

## There is no official sale

- No premine, no developer reward, no treasury, no sale.
- The only ways to get coins are mining them or receiving them from someone who did.
- Any offer to "sell KOZANE" or a "presale" has nothing to do with this project.

## Why layer signatures?

Public-key cryptography may be broken one day (quantum computers, mathematical advances, implementation flaws).
A KOZANE transaction is valid only if **all** four of these signatures are valid:

| Scheme | Security based on |
|---|---|
| Ed25519 | elliptic curves |
| RSA-3072-PSS | integer factorization |
| ML-DSA-65 (FIPS 204) | lattices |
| SLH-DSA-SHA2-192s (FIPS 205) | hash functions only |

Stealing coins requires breaking all four.

## Caution

- Participation in this project (including mining, holding, and trading) is entirely at your own risk, and we assume no responsibility for any losses incurred.
- On mainnet the wallet (`node.wallet.json`) is encrypted with a passphrase (on testnet only with `--encrypt`).
  **If you forget the passphrase, your coins are gone.** Keep the file and the passphrase in separate places.
- Signatures are large (about 23 KB per transaction), so fees and throughput are worse than Bitcoin's.
- The four-layer design protects against **forged signatures** when up to three schemes are broken. It does not protect against a stolen wallet file, a compromised computer, bugs in the node software, or 51% attacks.

## Design

- PoW: RandomX v2 with a KOZANE-specific configuration. Mineable with ordinary CPUs.
- 120-second blocks, difficulty adjusted every block. 50-coin reward, halving about every 4 years (about 105 million coins in total).
- See [SPEC.md](SPEC.md) for details.

## Contact

Bug reports, questions and anything else: **kozane.info@gmail.com**

## License

MIT ([LICENSE](LICENSE)).

## Running a node (Linux)

Setup instructions are in [section 7 of SPEC.md](SPEC.md#7-usage) (Python 3.11+, building liboqs and RandomX).

```
python3 -m kozane node --net test --mine --threads 4   # start a testnet node and mine
python3 -m kozane balance --net test                   # balance
python3 -m kozane send kz1... 1.5 --net test           # send coins
```

The main network (`--net main`) has not started yet. The launch date will be announced in advance.
