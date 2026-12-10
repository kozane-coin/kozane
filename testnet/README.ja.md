# KOZANE テストネット 参加手順

KOZANE の試験用ネットワーク（テストネット）に参加するための手順です。**テストネットのコインに価値はありません。** 売買もしないでください。

## 必要なもの

- Linux、macOS、または Windows の WSL（Ubuntu）
- Python 3.11 以上、git、cmake、C/C++ コンパイラ
  - Ubuntu / WSL: `sudo apt install -y python3 python3-venv git cmake build-essential`
  - macOS: `xcode-select --install` と `brew install cmake`
- メモリ: ノード本体で約 0.6 GB。採掘のプロセス1つにつき、さらに約 0.3 GB

## 1. 準備（最初の1回だけ、5〜10分）

```
unzip kozane-testnet.zip && cd kozane-testnet
./setup.sh
```

最後に `selftest OK` と表示されれば成功です。必要なものは、すべてこのフォルダの `.venv` に入ります（PC全体には何もインストールしません）。

## 2. ノードを起動して採掘する

```
.venv/bin/python kozane.py node --net test --mine
```

- 30秒ごとに、高さ・つながっている相手の数・残高が表示されます。
- 採掘のプロセスを増やすには `--threads 4` を付けます。
- 止めるときは Ctrl+C です。次に起動すると続きから始まります。

## 3. 送金する（ノードを起動したまま、別の端末で）

```
.venv/bin/python kozane.py info                      # 自分のアドレス（address）など
.venv/bin/python kozane.py balance                   # 残高
.venv/bin/python kozane.py send kz1... 1.5           # 1.5 コインを送る
```

- 採掘したコインは、100ブロック（約3時間20分）たつと使えるようになります。
- 送金には手数料（約0.0002コイン）がかかります。

## 4. 問題を見つけたら

**kozane.info@gmail.com** あてに、次のものを添えてメールでお知らせください。

- 何をしたら、何が起きたか
- `kozane.py info` の出力
- `.kozane-test/node.log` の最後の部分

## 知っておいてほしいこと

- ノードのデータとウォレットは `.kozane-test/` にあります。消せば最初からやり直せます。
- ポート 19333 を外から接続できるようにすると、ほかの参加者の役にも立ちます（必須ではありません）。
- テストネットは、予告なくリセットすることがあります。
- このソフトウェアは現状のまま提供され、安全性や動作は保証されません。参加は自己責任でお願いします。
