# KOZANE

English | [日本語](README.ja.md)

**A proof-of-work cryptocurrency that layers four independent signature schemes.**

> ### An "AI-resistant" cryptocurrency
> Rapid progress in AI may make cryptanalysis advance much faster than expected.
> KOZANE aims to be **a cryptocurrency with strong resistance to AI-driven cryptanalysis**.
> It layers four signature schemes, each built on a different kind of mathematics, and is designed so that its signatures cannot be forged even if up to three of them are broken.

The name comes from *kozane*, the small plates of Japanese armor. One plate is small, but hundreds of them laced together stop arrows.

## Important notices

- The KOZANE mainnet is scheduled to start on **Saturday, 12 December 2026, at 18:00 Japan Standard Time** (09:00 UTC). The schedule may change.
- KOZANE requires all four kinds of signatures and is designed to raise security, but this is **no guarantee of its security in the future**.
- The software is released under the MIT License.
- There is no premine, no sale, no developer reward and no fundraising.
- KOZANE is not legal tender, and **its value is not guaranteed**.
- This repository and its documents are **not a solicitation to invest**.
- For how KOZANE works and its risks, see the official website: **https://kozane.org**

## There is no official sale

- No premine, no developer reward, no treasury, no sale, no fundraising.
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

By design, stealing coins requires breaking all four.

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

## Desktop app (Windows / Mac)

For testnet participants there is a desktop app (wallet, mining and payments in one window). Download it from https://kozane.org. Its source is in [app/](app/).

## Running a node (Linux)

Setup instructions are in [section 7 of SPEC.md](SPEC.md#7-usage) (Python 3.11+, building liboqs and RandomX).

```
python3 -m kozane node --net test --mine --threads 4   # start a testnet node and mine
python3 -m kozane balance --net test                   # balance
python3 -m kozane send kz1... 1.5 --net test           # send coins
```

The main network (`--net main`) has not started yet. It is scheduled to start on 12 December 2026, 18:00 JST; news is posted on X at [@kozane_coin](https://x.com/kozane_coin).
