# KOZANE testnet: how to join

How to join the KOZANE test network. **Testnet coins have no value.** Please do not trade them.

## Requirements

- Linux, macOS, or WSL (Ubuntu) on Windows
- Python 3.11+, git, cmake, a C/C++ compiler
  - Ubuntu / WSL: `sudo apt install -y python3 python3-venv git cmake build-essential`
  - macOS: `xcode-select --install` and `brew install cmake`
- Memory: about 0.6 GB for the node, plus about 0.3 GB per mining process

## 1. Setup (once, 5-10 minutes)

```
unzip kozane-testnet.zip && cd kozane-testnet
./setup.sh
```

It succeeded if it ends with `selftest OK`. Everything goes into `.venv` in this folder; nothing is installed system-wide.

## 2. Run a node and mine

```
.venv/bin/python kozane.py node --net test --mine
```

- Every 30 seconds it prints the height, the number of peers and your balance.
- Add `--threads 4` for more mining processes.
- Stop with Ctrl+C. The next start continues where it left off.

## 3. Send coins (in another terminal, while the node runs)

```
.venv/bin/python kozane.py info                      # your address and more
.venv/bin/python kozane.py balance                   # your balance
.venv/bin/python kozane.py send kz1... 1.5           # send 1.5 coins
```

- Mined coins become spendable after 100 blocks (about 3 hours 20 minutes).
- A payment costs a fee of about 0.0002 coins.

## 4. If you find a problem

Send an email to **kozane.info@gmail.com** with:

- what you did and what happened
- the output of `kozane.py info`
- the last part of `.kozane-test/node.log`

## Good to know

- Node data and the wallet live in `.kozane-test/`. Delete it to start over.
- Opening port 19333 to the internet helps other participants (optional).
- The testnet may be reset without notice.
- This software is provided "as is", without any warranty of safety or correct operation. Participation is at your own risk.
