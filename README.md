# KOZANE

English | [日本語](README.ja.md)

**A proof-of-work cryptocurrency that layers four independent signature schemes.**

> ### An "AI-resistant" cryptocurrency
> Rapid progress in AI may make cryptanalysis advance much faster than expected.
> KOZANE aims to be **a cryptocurrency with strong resistance to AI-driven cryptanalysis**.
> It layers four signature schemes, each built on a different kind of mathematics, and is designed so that its signatures cannot be forged even if up to three of them are broken.

The name comes from *kozane*, the small plates of Japanese armor. One plate is small, but hundreds of them laced together stop arrows.

## Important notices

- The KOZANE mainnet started on **Saturday, 12 December 2026, at 18:00 Japan Standard Time** (09:00 UTC).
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

The main network (`--net main`) started on 12 December 2026, 18:00 JST; news is posted on X at [@kozane_coin](https://x.com/kozane_coin).

### Fast mining mode (1.1.0)

The mining screen has a "Fast mode" switch. It keeps the whole mining table (about 2 GB) in memory, which on many machines makes mining several times faster, up to about ten times.

- The blocks it finds and every hash value are exactly the same as in normal mode. Nothing records which mode was used, and the choice has no part in network consensus.
- It uses about 2.5 GB more memory. On a machine with less than 3 GB free it will be slow or will not work.
- The app **always starts in normal mode**; the choice is never saved. If anything goes wrong, restart the app. Your balance and wallet are not affected.
- If the memory cannot be allocated, mining simply carries on in normal mode.

From the command line, pass the number of threads to `--fast`.

```
python3 -m kozane node --net main --mine --threads 1 --fast 4   # fast mode, one process with four threads
```

<!-- notes:start -->
## Acknowledgements

The acknowledgements were written in Japanese; the original text comes first.

- 仮想通貨「KOZANE」のアルゴリズムにおける暗号とその関連仕様について、数学者のM氏にレビューいただきました。この場を借りて御礼申し上げます。
- 本プロジェクトにおける法令面の整理にあたり、トップコート国際法律事務所 弁護士 勝部泰之先生にご相談させていただきました。この場を借りて御礼申し上げます。
- 公開テストおよびレビューを通じて、不具合のご報告や改善のご提案を数多くいただきました。ご参加いただいた全ての方々に、この場を借りて御礼申し上げます。

Reference translation:

- The cryptography in the algorithm of the cryptocurrency KOZANE, and the specifications related to it, were reviewed by Mr. M, a mathematician. We would like to take this opportunity to express our gratitude.
- In sorting out the legal aspects of this project, we consulted 勝部泰之, attorney at law, of トップコート国際法律事務所. We would like to take this opportunity to express our gratitude.
- Through the public test and the reviews we received many bug reports and suggestions for improvement. We would like to take this opportunity to thank everyone who took part.

## Results of the testnet

Before the mainnet launch we ran a public testnet from 7 to 12 December 2026.

| Item | Result |
|---|---|
| Period | 7 to 12 December 2026 |
| Blocks | more than 2,500 |
| Average block interval | about 163 seconds (the target is 120) |
| Nodes run by the project | 3 (Japan, Singapore, United States) |
| Apps distributed | Windows and Mac (updated from 0.1.0 to 0.3.2) |
| Automated tests | all 62 pass (as of 1.0.0) |

During that period we confirmed the following on the live network.

- Payments carrying four signatures are created, verified and confirmed
- Mining, and the difficulty adjustment at every block
- When several miners find a block at the same time, all nodes settle on the same chain
- A release with a checkpoint built in is accepted by every node without trouble
- The update notice in the app, and continued operation across new versions
- A rehearsal of the mainnet launch (nothing is mined before the start time; mining begins at the start time)

One reason the average block interval is longer than the target: for testing we ran a node that kept switching its mining on and off.

## Issues raised and what we did

The main problems found in the test, in the reviews and in operation since the launch, and how each was handled.

| Issue | What we did |
|---|---|
| A node that stopped answering stayed in the list of peers | It is removed, and not learned again for a while |
| All blocks were kept in memory, which would run out eventually | Block bodies are now kept on disk |
| A node started before the launch time stopped with an error | It now starts and waits |
| The timestamp rules would have accepted blocks from 10 minutes before the launch | Blocks from before the launch time are not accepted |
| If the software is handed out early, blocks can be prepared before the launch | The software is released exactly at the launch time. The genesis block embeds the hash of a Bitcoin block from just before the launch |
| While catching up on blocks, the app wrongly said it could not connect | The condition for that notice was corrected |
| On a Mac, imported and backed-up wallet files could be read by other users of the same computer | They are saved as readable by the owner only, from the moment they are created |
| On the mainnet an unencrypted wallet file could be imported | The mainnet refuses such a file |
| A payment larger than the balance could be taken through the form | It is refused on entry and again before signing |
| The app sometimes did not start from a downloaded zip (Windows) | This is cleared automatically at start-up |
| It was not clear from the screen that the number of CPUs cannot be changed while mining | Pointing at the CPU slider while mining now says so |
| Right after start-up, mining could be started before the blocks had been fetched | Mining does not start while blocks are being fetched; the app asks to wait until it has caught up |
| Nodes on home connections were never told of waiting payments, so the blocks they mined carried none | Every node now fetches the waiting payments from its peers itself (1.0.3) |
| After the chain had split for a long stretch, a node could fail to catch up with the right branch | Catching up no longer stops half-way; it checks the peer's chain to its end (1.0.3) |
| Blocks mined where nobody can reach the node (a home connection) could fail to reach other nodes at all | A node now also sends the earlier block its peer is missing (1.0.4) |
| The app's count of blocks found stopped at 200, and went down when a payment arrived | It now counts every block that wallet mined (1.0.4) |
| On the mainnet the app never showed the notice that a new version is out | It now asks the network it is on (1.0.4) |
| The app's starting screen gave no sign that anything was happening | It now shows that it is working (1.1.0) |
| A new installation took several minutes to fetch the chain, because every block was asked for in its own request | Blocks now come a page at a time, and the screen shows how far along it is (1.1.1) |
| Starting the app took minutes once the chain had grown, because every stored block was hashed again | Stored blocks at or below the newest checkpoint are no longer hashed again, and the starting screen shows a percentage (1.1.2) |
| On a computer that had been mining for a long time, starting still took some twenty seconds: every stored block from a branch that lost was replayed from the first block | Such a block is now replayed only from the point where its branch left (1.1.3) |
| After a release that added a checkpoint, the app or a node could fail to start, because a stored block from a losing branch at that height is refused by the new checkpoint | Such a block is now skipped and start-up goes on (1.1.5) |

## Known limitations

**1. A 51% attack cannot be prevented.**
KOZANE is a proof-of-work currency. Whoever holds more than half of the network's computing power can undo confirmed payments (double spending). A currency that has only just started has little computing power in total and is exposed to this attack. The only defence is the checkpoint: each release fixes known blocks. For large payments, wait for enough confirmations.

**2. The four signatures prevent the forging of signatures, and nothing else.**
As long as even one of the four signature schemes remains unbroken, nobody can forge your signature. But a taken-over computer, a stolen wallet file, a lost password or a wrong recipient cannot be prevented. The four private keys live in one wallet file. If you lose both the wallet file and the password, nobody can recover your coins.

**3. The cryptography itself rests on assumptions.**
If all four schemes are broken, or if both underlying hash functions (SHA-2 and SHA-3) are broken, it is no longer safe. Bugs in the cryptographic libraries we use would affect it too. Adding a new signature scheme requires every node to update (a hard fork).

**4. The software is new and built for small scale.**
There is a single implementation, in Python, with no long record of operation. It is not suited to heavy use such as an exchange. Communication between nodes is simple and not encrypted. New nodes join the network through the project's initial nodes.

**5. Payments are large and take time to settle.**
A signature is about 22 KB per input. Blocks come about every two minutes. Mined coins cannot be spent until 100 blocks later (about 3 hours 20 minutes).

**6. There is no anonymity.**
Every payment and every address balance is visible to anyone.

## A note on safety

KOZANE layers four signatures built on different mathematics to prepare for advances in cryptanalysis, by AI or otherwise. We did our best in building it.

However, **it does not promise absolute safety.** As the known limitations above say, there may be attacks it cannot prevent and bugs not yet found. Expert review and the testnet reduce problems; they do not guarantee safety.

Use of KOZANE (mining, holding and transacting included) is entirely at your own judgement and risk.
