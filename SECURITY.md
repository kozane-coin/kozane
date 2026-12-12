# Security Policy / セキュリティポリシー

[English](#english) | [日本語](#日本語)

## English

### Reporting a vulnerability

Please report security problems **by email, not in a public issue**:

**kozane.info@gmail.com** (subject: `[SECURITY] ...`)

It helps if you include:

- the version (app version, or the commit of the source)
- what you did and what happened, with steps to reproduce if possible
- what you think an attacker could do with it

**Never send your wallet file or your password.** We will never ask for them.

### What happens next

- We aim to reply within 7 days.
- We check the report, and tell you whether we can reproduce it and what we plan to do.
- This is a small project without full-time staff. A fix may take time; we will keep you informed.

### Disclosure

- Please give us time to fix the problem before you publish it. As a guide, we ask for up to 90 days.
- When a fix is released, we describe the problem and the fix in public (in the README or the release notes).
- For a problem that puts funds or the network at risk, we may release the fix first and publish the details later, so that users have time to update.
- We credit the reporter by name or handle, if you wish. Tell us if you prefer to stay anonymous.

### Scope

In scope:

- the consensus rules and the validation of blocks and transactions
- the composite signature (creation, verification, parsing)
- the wallet (key generation, storage, encryption)
- the node (peer-to-peer communication, storage, the local interface)
- the desktop app (Windows / Mac) and the downloads on kozane.org

Out of scope:

- attacks that need a majority of the network's computing power (a known limitation of proof of work; see "Known limitations" in the README)
- theft of a wallet file or password from a computer that is already compromised
- problems in third-party libraries with no KOZANE-specific impact (please report those to the library; do tell us if KOZANE is affected)
- phishing, impersonation and other social engineering

### Supported versions

Only the latest release is supported. Please check that the problem still exists in the latest version before reporting.

### No bounty

KOZANE has no premine, no sale and no fundraising, so there is no bug bounty. We can offer our thanks and a public credit.

---

## 日本語

### 脆弱性の報告

セキュリティ上の問題は、**公開の Issue ではなく、メールで**お知らせください。

**kozane.info@gmail.com**（件名: `[SECURITY] ...`）

次の内容を添えていただけると助かります。

- バージョン（アプリの版、またはソースのコミット）
- 何をしたときに、どうなったか（可能であれば、再現の手順）
- 攻撃者がそれを使って何をできると考えるか

**ウォレットファイルとパスワードは、絶対に送らないでください。** 運営から求めることもありません。

### 報告のあと

- 7日以内の返信を目指します。
- 内容を確かめ、再現できたかどうかと、今後の対応をお伝えします。
- 専任の担当者がいない小さなプロジェクトです。修正に時間がかかることがありますが、状況はお知らせします。

### 公表の方針

- 公表は、修正の時間をいただいてからにしてください。目安として、最長90日の猶予をお願いします。
- 修正を公開するときに、問題の内容と対応を公表します（README またはリリースの説明）。
- 資産やネットワークに危険が及ぶ問題では、利用者が更新する時間を取るために、修正を先に公開し、詳細を後から公表することがあります。
- ご希望があれば、報告者のお名前またはハンドル名を記載します。匿名をご希望の場合は、その旨をお知らせください。

### 対象

対象:

- 合意のルールと、ブロック・取引の検証
- 複合署名（作成・検証・データの解釈）
- ウォレット（鍵の生成・保存・暗号化）
- ノード（ノード間の通信、保存、ローカルの操作窓口）
- デスクトップアプリ（Windows / Mac）と、kozane.org の配布物

対象外:

- ネットワークの計算力の過半を必要とする攻撃（プルーフ・オブ・ワークの既知の制約です。README の「既知の制約」をご覧ください）
- すでに乗っ取られた PC からの、ウォレットファイルやパスワードの盗難
- 外部のライブラリの問題で、KOZANE に固有の影響がないもの（そのライブラリへご報告ください。KOZANE に影響がある場合は、ぜひお知らせください）
- フィッシング、なりすましなどの、人をだます手口

### サポートする版

最新の版だけをサポートします。報告の前に、最新の版でも問題が起きることをご確認ください。

### 報奨金はありません

KOZANE にはプレマイン・販売・資金調達がないため、報奨金（バグバウンティ）はありません。お礼と、公開の場でのお名前の記載でお応えします。
