# achichi-notifier

YouTube チャンネル [@AchichiMela](https://www.youtube.com/@AchichiMela) の更新を Discord に通知する Bot です。

| 検知するもの | 通知の見出し | 補足 |
|---|---|---|
| 動画 | 🎬 新しい動画が公開されました | プレミア公開は予定作成時に通知 |
| ショート | 📱 新しいショートが公開されました | |
| 配信枠の作成 | 📅 配信枠が作成されました | 開始予定時刻を Discord のローカル時刻表示で添付 |
| 配信開始 | 🔴 配信が始まりました | 枠を作ってあった配信も、始まったときにもう一度通知（確認の間隔ぶん、数分遅れることがあります）。枠なしで即配信した場合も同じ見出し |
| 投稿 | 📝 新しい投稿がありました | 本文・画像・アンケート選択肢を表示 |
| メン限投稿 | 🔒 メンバー限定の投稿がありました | **内容は一切載せずリンクのみ**。自宅の PC（Windows／Mac）に Cookie を入れた場合だけ、その PC が起動している間に検知（[6.](#6-メン限投稿用の-cookie自宅の-pc-にだけ置く) 参照） |
| 予定表（フリーチャットのサムネイル） | 📅 予定表が更新されました | フリーチャットの枠のサムネイル（週間予定表）が変わったとき、新しい画像を付けて送ります。試験中のため `--kinds` に `schedule` を入れた送り先だけ |
| 再生回数の節目 | 🎉 200万回再生を突破しました | `milestone` で登録した動画が、登録した再生回数を超えたとき 1 回。すべての送り先に送ります。達成の予想は `--kinds` に `forecast` を入れた送り先にだけ、1 日 1 回通知音なしで |
| メン限投稿の編集 | ✏️ メンバー限定の投稿が編集されました | **内容は載せずリンクと「変わったところ」（本文・画像・アンケート・添付動画）のみ**。ほかの種類と同じく、main と（`--kinds` で外していない）すべての送り先に送ります |

メン限の動画・配信は、タイトルが YouTube 上で公開されているため、タイトル付きで「🔒 メンバー限定」と表示します。

## 仕組み

```
Windows PC（主系・タスクスケジューラで 5 分ごと）
  └ 動画・ショート・配信・投稿（Cookie があればメン限投稿も）を確認 → Discord に通知

Mac launchd（予備系・3 分ごとに起動）
  ├ Windows が 15 分以上成功していないとき → 上と同じ確認を代行
  └ Mac に Cookie があり、Windows 側の Cookie が動いていないとき → 10 分ごとにメン限投稿だけを確認

GitHub Actions：テスト専用（push のたびに自動テスト。Bot の実行には使いません）

既読状態は Discord の非公開チャンネル（#管理）に JSON 添付で保存し、全員で共有
（どれが動いても二重通知になりません）
```

> **GitHub Actions で Bot を動かさない理由**: GitHub の規約では、GitHub のサーバーで動く Actions は「そのリポジトリのソフトの開発・テスト・公開」に使うものとされ、常駐 Bot の実行はグレーです（違反と判断されるとアカウント停止もありえます）。また 5 分ごとの定期実行は遅れたり発火しなかったりします。そのため Bot は自宅の PC で動かし、GitHub は自動テストだけに使います。

- 情報源（API キー不要）
  - RSS フィード: 動画・ショート（ときどき HTTP 404 を返します。3 つのタブがどれも動画を返した回は、RSS が失敗しても成功として扱い、ログに INFO で残すだけにします）
  - チャンネルの「動画・ショート・ライブ」タブ: RSS より更新が早く、配信予定の枠やメン限動画も載る
  - 各動画の視聴ページ: 種類（配信予定 / 配信中 / プレミア公開 / アーカイブ）と開始予定時刻の判定
  - 投稿タブ: ログアウト状態で公開投稿を取得。Cookie があればログイン状態でも取得し、メン限投稿を見分ける
- **メン限投稿の見分け方**: 投稿タブを「ログインあり」と「ログインなし」の両方で開き、**ログインしたときだけ見える投稿**、または「メンバー限定」バッジが付いた投稿をメン限とみなします。判断がつかないものは安全側（メン限扱い＝リンクのみ）に倒します。ログインなしのページが取れなかった回は、バッジ付きの投稿だけを通知し、残りは次回に回します。
- **Mac は予備系**です。主系（Windows）の最終成功から `FALLBACK_AFTER_MINUTES`（既定 15 分）が過ぎたときだけ全体の確認を代行します。それ以外の回は、Mac に Cookie があり主系の Cookie が動いていなければメン限投稿の確認（`MEMBER_CHECK_MINUTES`、既定 10 分ごと）だけを行い、公開投稿は主系に任せます。
- 初回実行時は、その時点で見えている動画・投稿をすべて既読扱いにし、通知は送りません（Cookie を入れて最初のメン限確認でも、既存のメン限投稿は既読扱いになります）。
- **メン限投稿の編集**: ログイン状態の投稿タブ（1 ページ目、最近の 10 件ほど）に載っているメン限投稿を、本文・画像・アンケート・添付動画ごとの短いハッシュで覚えておきます。ハッシュは Bot のトークンから作った鍵付きで、#管理 の共有状態を読めても内容は分かりません。変わっていて YouTube の表示に「（編集済み）」が付いていれば、「✏️ メンバー限定の投稿が編集されました」を送ります。
  - 編集のたびに 1 回ずつ送ります（前の版に戻した場合も送ります）。一時的な読み違いで送らないよう、**同じ変化を 2 回の確認で続けて見てから**送ります（確認の間隔ぶん遅れます）。
  - 送り先: ほかの種類と同じく、main と、`--kinds` で外していないすべての送り先です。ただし `member_post`（メン限投稿の通知）を外した送り先には送りません。
  - **本文の何行目が変わったか（試験中・`edit_lines` を入れた送り先だけ）**: 本文は行ごとの鍵付きハッシュでも覚えておき、`--kinds` に `edit_lines` を入れた送り先への通知だけ、「変わったところ」を「本文（25 行中 2 行目を書き換え、5 行目を追加）」のように**行番号だけで**表します（文面は一切載せません）。
    - 行は空行を除いて数えます（空白や、見えない文字だけの行も空行の扱い）。行番号や行数を出すときは「※ 行は空行を除いて数えています。」を添えます。
    - 書き方: 最初に今の本文の行数（「25 行中」）を書き、そのあとに「3 行目を書き換え」「2〜3 行目を書き換え（元は 1 行）」「5 行目を追加」「3 行目のあとの 1 行を削除」「先頭の 1 行を削除」「最後の 2 行を削除」を並べます。行番号は今の本文の番号です。すべての行が変わったときは「全体を書き換え」、すべての行を消したときは「すべての行を削除」、空行や行頭・行末の空白だけの変更は「空行・空白だけ」です（この 3 つには行数を付けません）。5 か所以上は「ほか N か所」とまとめます。
    - main と、`edit_lines` を入れていない送り先は、これまでどおり「本文」だけです。1 つのチャンネルには 1 通しか送らないので、同じチャンネルに送る送り先が**すべて** `edit_lines` を入れているときだけ行番号を付けます。送れなかった通知の送り直しも、そのときの設定で決めます。
    - 行を覚える前（この機能を入れる前）の版との比較や、400 行を超える本文では「本文」だけになります。
  - 初めて見た投稿（新しい投稿や、この機能を入れたときに載っていた投稿）は覚えるだけです。「（編集済み）」が付かないまま変わったものと、1 回の確認で 3 件以上が一度に変わったもの（印の有無を問いません）は、YouTube 側の表示の変更とみなして覚え直すだけにします。同じ画像の大きさや配信元の違いは編集とみなしません。
  - 送れなかった通知は次の確認で送り直し、見つけてから 72 時間（`MAX_AGE_HOURS`）たっても届かなければ打ち切ります。
  - 1 ページ目から外れた古い投稿の編集、2 枚目以降の画像だけの変更、公開投稿の編集は検知しません。Bot のトークンを作り直すと、覚えている投稿はすべて覚え直しになります（その間の編集は送りません）。
  - **どこが変わったかを見る（Bot を動かしている PC だけ）**: Bot を動かしている PC は、メン限投稿の文面を .env と同じフォルダの `member_post_versions.json`（`POST_ARCHIVE_FILE`）にも残します。Windows では `%LOCALAPPDATA%\achichi-notifier` で、同期も共有もされません。Discord・#管理 の共有状態・ログには載せません。その PC で `post-edits <通知のリンク>` を実行すると、その編集で本文のどの行のどこが変わったか（`[-消した部分-]{+足した部分+}`）と、画像・アンケート・添付動画の前後を表示します。リンクを付けなければ、変わった投稿の一覧を表示します。
    - 新しい版として残すのは、同じ内容を 2 回の確認で見てからです（一時的な読み違いは残しません）。表示する時刻の幅（「〇〇〜〇〇 のあいだに変更」）は、前の版を最後に見た確認と、新しい版を初めて見た確認です。
    - 記録を始める前の版は残っていないので、それより前の編集は比べられません。30 日間見なかった投稿は忘れ、1 つの投稿につき新しい 20 版まで残します。
    - Windows の PowerShell では次のように実行します（リンクは `'...'` で囲む）。読めない記録ファイルは `member_post_versions.json.broken` に移して新しく記録し直します。

      ```powershell
      & "$env:LOCALAPPDATA\achichi-notifier\venv\Scripts\python.exe" -m achichi_notifier --env-file "$env:LOCALAPPDATA\achichi-notifier\.env" post-edits 'https://www.youtube.com/post/…#edit-1-…'
      ```
- 取りこぼしや状態の消失があったときに大量通知しないよう、`MAX_AGE_HOURS`（既定 72 時間）より古いものは通知しません。配信枠・プレミアは開始予定時刻、配信中のものは常に新しいもの、アーカイブは配信の終了時刻で判断します（YouTube の公開日は枠を作った日なので、前もって作って後から公開した枠も通知されます）。
- **フリーチャットの枠は通知しません。** タイトルに「フリーチャット」「フリチャ」「Free Chat」などが入った配信枠は、見つけても既読にするだけです（全角・半角や大文字・小文字の違いも同じ扱い）。対象は配信（枠・配信中・アーカイブ）だけで、動画やショートは除外しません。条件は `EXCLUDE_LIVE_TITLES` で変えられます。配信が始まったときの通知も同じ条件で送りません。枠のサムネイル（週間予定表）の変更だけは、`schedule` を入れた送り先に「予定表」として送ります（下の「予定表」を参照）。
- **配信開始の見つけ方**: 枠の通知を送った配信は、ライブタブで「ライブ」と表示されたとき、または開始予定時刻の 10 分前からは毎回、視聴ページで配信中かどうかを確かめ、始まっていれば「🔴 配信が始まりました」を 1 回だけ送ります。同じ配信の通知は「📅 枠」と「🔴 開始」の 2 回です。
  - 確認したときにもう終わっていた配信（PC がスリープしていた間の配信など）には、開始の通知を送りません。
  - 開始予定から 12 時間たっても始まらない枠は、ライブタブに「ライブ」と出るまで確かめるのをやめます。開始予定が変わったときは、新しい時刻に合わせます。
  - 開始の通知は枠の通知と同じ送り先・同じメンションに届きます（送り先の種類 `live` に含まれます）。
- **ほかのチャンネルの配信（コラボなど）**: Bot はこのチャンネルのタブしか見ないので、相手のチャンネルで行う配信は手で登録します。`uv run python -m achichi_notifier watch <配信の URL>` で登録すると、開始予定時刻の 10 分前から毎回確かめ、始まったら「🔴 配信が始まりました」を 1 回送ります（枠の通知は送りません）。**送り先は .env の送り先（main）だけ**です。ほかの送り先にも送るときは、その送り先の `--kinds` に `collab` を加えます（[送り先の追加](#別のサーバーにも通知する送り先の追加)の表を参照。登録した配信がこのチャンネルのものだった場合や、このチャンネルのタブにも載っている場合は、ふだんの配信と同じすべての送り先に送ります）。それより前も 30 分ごとに確かめるので、前倒しで始まっても、配信が続いていれば 30 分以内に気づきます。一覧は `watch --list`、取り消しは `watch --remove <URL>`（外したあとや、延期で確認をやめたあとでも、もう一度 `watch` で登録し直せます）。
- **サムネイルの変更**: このチャンネルの配信（予定の枠・アーカイブ）・動画・ショートのサムネイルが変わると、「🖼️ サムネイルが変更されました」を**変更前と変更後の画像を並べて** 1 回送ります。**すべての送り先**に送ります（送らない送り先は `--kinds` から `thumbnail` を外します）。
  - 対象はチャンネルの全動画です（1 日 1 回、各タブを最後のページまで読み直します）。確認の間隔は、変わりやすいもの（開始前の枠・配信中の枠、開始から 48 時間以内の配信、Bot が見つけてから 48 時間以内の動画・ショート、48 時間以内にサムネイルが変わったもの）が 5 分ごと（毎回）、各タブの 1 ページ目に載っているそのほかのものが 30 分ごと、それより古いものが 2 時間ごとです。変わるたびに 1 回ずつ送ります。ただし確認と確認のあいだに 2 回以上変わった場合は、最後の版だけを送ります（YouTube は今の画像しか返さないので、途中の版はあとから取れません）。
  - YouTube のサムネイル画像には「いつ設定されたか」の版番号が付いていて、それが新しくなったかを 1 本あたり数百バイトの問い合わせで確かめます（キャッシュに古い画像が残っていても見逃しません）。
  - 変更前の画像は、主系の PC の `thumbs` フォルダ（Windows: `%LOCALAPPDATA%\achichi-notifier\thumbs`。.env と同じ場所）に 1 本 1 枚（100〜300 KB）ずつ保存しておきます。100 本で約 20 MB です。消えていた場合は変更後の画像だけを送ります。
  - 見張り始めた時点のサムネイル、`EXCLUDE_LIVE_TITLES` に当てはまる配信（フリーチャットなど。こちらは下の「予定表」として送ります）、画像が前と同じだった場合は通知しません。3 時間で 10 本以上変わったときは YouTube 側の作り直しとみなし、通知せずに #管理 に知らせます。送れないまま `MAX_AGE_HOURS`（既定 72 時間）が過ぎた変更も送りません。
  - チャンネルで Bot に「ファイルを添付」の権限がない場合は、画像を添付せず、変更後の画像へのリンクで送ります（変更前の画像は付きません）。一部の送り先にだけ一時的に送れず、あとで送り直す場合も同じ形です。送り直す前にサムネイルがまた変わったときは、その送り直しはやめます（リンクが新しい画像を指してしまうため。次の変更の通知に変更前の画像として載ります）。
  - 確認がうまく動かない状態（i.ytimg.com に届かない・確認方法が使えなくなった・全動画の一覧を 30 時間以上取得できない など）が 30 分続いたときも #管理 に知らせます（1 日 1 回まで）。サムネイルの確認は 1 回あたり最大 60 秒で打ち切るので、動画・配信の通知には影響しません。
- **予定表（フリーチャットのサムネイル・試験中）**: このチャンネルはフリーチャットの枠のサムネイルに週間予定表を載せていて、更新すると待機画面も変わります。`EXCLUDE_LIVE_TITLES` に当てはまる枠（フリーチャットなど）のサムネイルが変わると、「🖼️ サムネイルが変更されました」の代わりに「📅 予定表が更新されました」を**新しい画像だけ大きく**付けて 1 回送ります（週の頭の更新も、週の途中の差し替えも、そのつど。開始前の枠は 5 分ごとに確かめます）。
  - **`--kinds` に `schedule` を入れた送り先だけ**に送ります（main には送らず、省略時の種類にも入りません）。
  - Bot が動いている間に新しく作られたフリーチャットの枠は、最初のサムネイルも予定表として送ります（YouTube が選んだ場面のままなら、自分のサムネイルが設定されるまで待ちます）。Bot を入れたときからあった枠の、その時点のサムネイルは送りません。
  - 今の予定表をすぐ確かめるには `preview --send --dest <送り先> --only schedule`（`--silent` を付けると通知音・プッシュなし）。
- **再生回数の節目**: `uv run python -m achichi_notifier milestone <動画の URL>... [--views 200万]` で登録した動画が、その再生回数を超えると「🎉 200万回再生を突破しました」を 1 回送ります（確認したときの再生回数、公開から何日目か、今のタイトルとサムネイル付き）。`--views` を省くと次のきりのよい数（1,915,777 回なら 200万）。**すべての送り先**に送ります（送らない送り先は `--kinds` から `milestone` を外します。2026-12-17 より前に追加した送り先は保存した種類のままなので、`milestone` を足します。下の「別のサーバーにも通知する」を参照）。
  - 再生回数は 5 分ごとの確認のたびに読みます。`.env` に `YOUTUBE_API_KEY`（YouTube Data API v3 のキー）があれば、登録した動画をまとめて 1 回で読みます（1 回 1 ユニット、1 日 288 ユニット。無料枠は 1 日 1 万）。キーが無いときや API が失敗したときは視聴ページで読みます（1 回の確認で 2 本まで。届きそうになるまでは最長 1 時間おき、近づくと間隔を縮めます）。キーはヘッダーで送り、URL やログには出しません。
  - **ゴールが近いとき**（API で読めていて、最近のペースなら次の確認までに届きそうなとき）は、その回の確認がほかの通知を送ったあとも 1 分おきに読み直し、届いたらすぐ送ります（最後の読み直しは確認の開始から 2 分 50 秒。Windows のタスクは 4 分で止められ、次の確認は 5 分後に始まるため）。待つ前に状態をいったん保存し、待つたびに保存された状態を読み直すので、そのあいだの `milestone --remove` や `dest` の変更も効きます。停止（`stop`）も待つたびに確かめます。1 回の読み直しは 1 ユニットで、近いあいだの確認だけ長くなります。YouTube の再生回数そのものが数分おきにしか変わらないため、早まるのは平均 2 分ほどです。
  - 超えたのを確かめた再生回数を記録し、送れなかったら次の確認で送り直します（二度は送りません）。受け取る送り先が無いあいだは送らずに待ちます。配信中・配信予定・プレミア公開前の動画は登録できません。視聴ページが「削除・非公開」を 24 時間示し続けたら確認をやめ、#管理 に知らせます。API や視聴ページで読めない状態が続いたときも #管理 に知らせます（1 日 1 回まで）。
  - **達成の予想**: 確認のたびに読んだ再生回数をおよそ 1 時間に 1 回記録し（14 日分）、最近の日ほど重く見た時間帯ごとの伸びから、届く時刻を出します（最近で一番伸びた日・鈍かった日のペースなら、という幅も）。記録が 3 時間分たまるまでは出さず、1 日分たまるまではここまでの平均のペースで見積もります。毎日 21 時（日本時間）からの、予想を出せる最初の確認で 1 回、`--kinds` に `forecast` を入れた送り先にだけ通知音なしで送ります（試験中のため main には送らず、省略時の種類にも入りません）。最後に読めてから 1 時間以上たっているときは、いつの再生回数かも書きます。
  - 一覧と予想は `milestone --list`、取り消しは `milestone --remove <URL> [--views 200万]`。超えた節目のあとで次の節目（`--views 300万` など）を登録すると、それまでの記録を引き継いで予想します。
- **タイトルの変更**: このチャンネルの配信（予定の枠・アーカイブ）・動画・ショートのタイトルが変わると、「✏️ タイトルが変更されました」を**変更前と変更後のタイトルを並べて** 1 回送ります（今のサムネイル付き）。**すべての送り先**に送ります（送らない送り先は `--kinds` から `title` を外します）。
  - 各タブの 1 ページ目は 5 分ごと、それより古いものは 1 日 1 回の全動画の一覧でタイトルを見比べます（そのための通信は増えません）。違っていたら、その動画の視聴ページで新しいタイトルを確かめてから送ります（1 回の確認で 3 本まで、残りは次の確認で）。一覧の更新が遅れて古いタイトルに戻ったように見えても送りません（一覧と視聴ページの食い違いは 3 時間ごとに確かめ直します）。新しい動画・枠は、新着の通知に出したタイトル（視聴ページのもの）から見張り始めます。RSS のタイトルは更新が遅れることがあるので使いません。
  - 見張り始めた時点のタイトルと、変更前か変更後が `EXCLUDE_LIVE_TITLES` に当てはまる配信（フリーチャットなど）は通知しません。3 時間で 5 本以上変わったときは YouTube 側の変化とみなし、通知せずに #管理 に知らせます（確かめ終わるまで、5 本に届きうるあいだは通知を待ちます）。送れないまま `MAX_AGE_HOURS`（既定 72 時間）が過ぎた変更も送りません。確認と確認のあいだに 2 回以上変わった場合は、最後のタイトルだけを送ります。前のタイトルに戻した場合も、変更として送ります。
- **配信のチャット欄の書き込み**: フリーチャットなどのチャット欄に、このチャンネル（@AchichiMela）が書き込んだお知らせを記録し、**すべての送り先**に送ります。`uv run python -m achichi_notifier chat <配信の URL>` で登録すると、5 分ごとの確認のたびにそのチャット欄を読みます。
  - 記録するのは、**このチャンネル自身の書き込み**（スーパーチャットなども）と、**固定されたメッセージ**です。固定メッセージは、このチャンネルの配信のチャットなら誰の書き込みでも記録します（固定できるのはチャンネルとモデレーターだけです）。ほかのチャンネルの配信を登録した場合は、このチャンネルの書き込みだけを記録します。
  - **送り先**: .env の送り先（main）と、`dest add` のすべての送り先です（送らない送り先は `--kinds` から `chat` を外します）。新しく記録した書き込みを「💬 チャット欄に書き込みがありました」、初めて見たときに固定されていたものを「📌 チャット欄のメッセージが固定されました」として 1 件ずつ送ります（記録済みの書き込みがあとから固定されても、もう一度は送りません）。本文は埋め込みの中にだけ入れるので、書き込みに @everyone などがあっても誰にも通知されません。登録したときチャット欄に見えていたものは記録だけして送りません。送れなかったものは次の確認で送り直します。書き込みから 72 時間（`MAX_AGE_HOURS`）を過ぎたものは送りません（古い書き込みをいま固定した場合も）。1 回の確認で送るのは 10 件までで、残りは次の確認で送ります。Bot を止めているあいだのものは、ほかの通知と同じく再開しても送りません。
  - 記録したものは状態ファイルに残し（新しいほうから 1000 件まで。読んでいるチャットにいま固定されているものは古くても残します）、`chat --log` で見られます（`--limit 0` ですべて、URL を付けるとその配信の分だけ。送信待ちのものには印が付きます）。新しく記録するたびに notifier.log にも 1 行書きます。
  - 読むのはチャット欄のポップアウト画面で、最近の書き込みおよそ 60 件と固定メッセージが載っています（フリーチャットでは 1 日分以上）。5 分のあいだにそれより多く書き込まれると間の書き込みを読めないことがあり、そのときはログに残し、`chat --list` に「取りこぼしの可能性」として回数を出します。前回の続きから読む方法は YouTube 側で数分で使えなくなるため使っていません。
  - チャットを読めない状態が続くと `chat --list` に理由を出します（#管理 には知らせません）。1 時間以上読めないチャットは、その後 1 時間に 1 回だけ試します。読めないあいだは視聴ページも 1 時間に 1 回確かめ、配信が終わってアーカイブになっていたら読むのをやめます。最後に読めたあとで配信が終わっていた場合は、その間の書き込みを読めていないので「取りこぼしの可能性」に数えます。視聴ページが「削除済み・非公開」を 24 時間示し続けたときも読むのをやめます（ボット確認などの一時的な失敗では止めません）。
  - 一覧は `chat --list`、取り消しは `chat --remove <URL>`（記録した書き込みは残ります。外したあとや読むのをやめたあとでも、もう一度 `chat` で登録し直せます）。
  - チャットの確認は 1 回あたり最大 45 秒・5 配信までで、うまくいかなくてもほかの通知には影響しません。

---

## セットアップ

### 1. Discord Bot を作る

1. <https://discord.com/developers/applications> で **New Application**
2. **Bot** タブで **Reset Token** を押してトークンを控える（他人に見せない）。Privileged Gateway Intents は全部 OFF のままで OK。
3. **OAuth2 → URL Generator** で次を選び、生成された URL からサーバーに招待する
   - Scopes: `bot`
   - Bot Permissions: `View Channels`, `Send Messages`, `Embed Links`, `Attach Files`, `Read Message History`
   - メンション不可設定のロールを `MENTION_*` で通知する場合は `Mention Everyone` も選ぶ
4. Discord の **設定 → 詳細設定 → 開発者モード** を ON にする。チャンネルを右クリック → **ID をコピー** で ID を取得できるようになる。

### 2. チャンネルを用意

- **通知用チャンネル**: 通知が流れる場所（`DISCORD_CHANNEL_ID`）
- **状態保存用チャンネル**（例: `#管理`）: 非公開にして Bot だけが読み書きできるようにする（`DISCORD_STATE_CHANNEL_ID`）。状態ファイルのメッセージと、Cookie の警告（[下記](#管理-に届く-cookie-の警告)）がここに投稿されます。**状態メッセージは削除しないでください。**

### 3. ローカルで動作確認

```bash
cd ~/Documents/DiscordBot_achichi
cp .env.example .env    # 値を埋める
uv sync
```

Bot として一度ゲートウェイにログインし、権限と YouTube へのアクセスを確認します。Discord の仕様上、Bot は一度ゲートウェイに接続しないとメッセージを送れないため、**最初に必ず実行してください**。

```bash
uv run python -m achichi_notifier check
```

最新の動画・ショート・投稿を 1 件ずつ、通知と同じ見た目で出力します。配信は、立っている枠か配信中のものがあるときだけ出します（アーカイブと、`EXCLUDE_LIVE_TITLES` に当てはまるフリーチャットなどの枠は出しません）。フリーチャットの枠が立っていれば、その今のサムネイルを予定表の通知（`schedule`）として出します。`--only schedule` のように種類を絞れます（`--kinds` と同じ名前。絞った種類を送れなかったときは、理由を表示して終了コード 1）。`--send` を付けると実際にチャンネルへ投稿します。投稿したプレビューは本物の通知と同じ見た目で、通知音やスマホへのプッシュ通知も普通に鳴ります（誰にもメンションはしません。`--silent` を付けると鳴りません）。文末に見えない目印（ゼロ幅スペース）が付いていて、Bot はこれで本物の通知と区別します。古い版の Bot が動いている間は区別できないため、送らずに更新を促します（Windows と Mac の両方を更新してから使ってください）。

```bash
uv run python -m achichi_notifier preview
```

```bash
uv run python -m achichi_notifier preview --send
```

### 4. Windows PC（主系）

電源を入れっぱなしにできる Windows PC を主系にします（あとでミニ PC を買ったら、同じ手順で移せます）。以下は Windows の **PowerShell** で実行します（スタートメニューで「PowerShell」と検索）。

1. 必要なツールを入れる（入れたら PowerShell を**いったん閉じて開き直す**）

   ```powershell
   winget install --id=Git.Git -e
   winget install --id=astral-sh.uv -e
   ```

   Windows 10 では winget が「ソースを更新できませんでした」で失敗することがあります。その場合 uv は、[公式の配布ページ](https://github.com/astral-sh/uv/releases)の `uv-x86_64-pc-windows-msvc.zip` を展開して `uv.exe` を `%USERPROFILE%\.local\bin` に置き、そのフォルダをユーザーの PATH に追加すれば使えます（チェックサム `.sha256` で照合してください）。

2. コードを取ってくる。**「ドキュメント」には置かない**でください（OneDrive と同期されていることが多く、トークン入りの `.env` や Cookie がクラウドに上がります）

   ```powershell
   cd $HOME
   git clone https://github.com/mokusei256/achichi-notifier
   cd achichi-notifier
   ```

3. 設定ファイル `.env` を作る。中身は Mac の `~/Documents/DiscordBot_achichi/.env` と同じ値（Bot トークンと 2 つのチャンネル ID）にします。**トークンはチャットやクラウドに貼らず**、USB メモリなどで移すか、メモ帳に直接入力してください。

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

4. （任意）メン限投稿も Windows で検知する場合は、Cookie を `cookies.txt` としてこのフォルダに置く（[6.](#6-メン限投稿用の-cookie自宅の-pc-にだけ置く) 参照）

5. インストールする（タスクスケジューラに 5 分ごとの実行が登録され、すぐに 1 回動きます）

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\install.ps1
   ```

6. 確認する（❌ が出なければ OK。コマンドはインストールの最後に表示されます）

   ```powershell
   & "$env:LOCALAPPDATA\achichi-notifier\venv\Scripts\python.exe" -m achichi_notifier --env-file "$env:LOCALAPPDATA\achichi-notifier\.env" check
   ```

   > **メン限投稿用の Cookie は「Bot 用 Firefox」がおすすめ**: `install.ps1 -FirefoxProfile` で設定します（[6.](#6-メン限投稿用の-cookie自宅の-pc-にだけ置く) の「おすすめ」）。毎日の再起動などで**サインインしていなくても動かしたい**場合は、普段使っている自分のアカウントのまま「管理者として実行」した PowerShell で `-RunWithoutSignIn` を付けて実行します（パスワードは保存しない方式です。一度設定すると、次からはスイッチなしで再実行しても引き継がれます。元に戻すときは `-SignInOnly`）。別の管理者アカウントでサインインして実行すると、そのアカウント用に入ってしまうので注意してください。

7. **スリープしない設定にする**: 設定 → システム → 電源 → 「電源接続時に、次の時間が経過した後にデバイスをスリープ状態にする」を「なし」。スリープ中は動きません。

補足:

- アプリは `%LOCALAPPDATA%\achichi-notifier` にコピーして動かします（`.env` と Cookie は本人だけが読める権限）。画面は出ず、ログは `notifier.log` に書かれます（1MB ごとに切り替え）。
- タスクは**サインインしている間**に動きます（画面がロックされていても動きます）。手動で再起動したらサインインしてください。
- Windows Update の自動再起動のあとも動き続けるように、**設定 → アカウント → サインイン オプション →「更新後にサインイン情報を使用して、デバイスのセットアップを自動的に完了する」を オン**にしておいてください（オフだと、誰かがサインインするまで止まります。そのあいだは Mac が代わりに確認し、#管理 に「主系の PC が止まっています」と届きます）。
- コードを更新するとき: `cd $HOME\achichi-notifier` → `git pull` → `install.ps1` をもう一度実行。`.env` や Cookie を変えたときも `install.ps1` を再実行します（実行中の確認が終わるのを待ってから入れ替えます）。
- 主系を Windows に移したら、Mac 側はそのまま予備系として動きます（設定変更は不要）。

ログを見る／今すぐ 1 回動かす／止める:

```powershell
Get-Content -Wait -Tail 20 "$env:LOCALAPPDATA\achichi-notifier\notifier.log"
Start-ScheduledTask -TaskName achichi-notifier
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\uninstall.ps1          # タスクだけ削除
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\uninstall.ps1 -Purge   # アプリと Cookie のコピーも削除
```

#### 毎日決まった時刻に再起動する（任意）

PC 全体の設定なので、**管理者として開いた PowerShell** で自分で実行してください（例: 毎日 4:00、60 秒前に予告）。Bot のタスクを `-RunWithoutSignIn` で登録しておくと、再起動後にサインインしなくても動き続けます。

```powershell
$a = New-ScheduledTaskAction -Execute "shutdown.exe" -Argument '/r /t 60 /c "Daily restart"'
$t = New-ScheduledTaskTrigger -Daily -At 04:00
Register-ScheduledTask -TaskName "DailyRestart" -Action $a -Trigger $t -User "SYSTEM" -RunLevel Highest -Force
```

やめるときは `Unregister-ScheduledTask -TaskName DailyRestart`。

#### ミニ PC に移すとき

新しい PC で 1〜7 をやり直し、動いたのを確認してから古い Windows で次を実行します（タスクとアプリ・Cookie のコピーを削除し、クローンに残った `.env` も消します）。

```powershell
cd $HOME\achichi-notifier
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\uninstall.ps1 -Purge
Remove-Item .\.env
```
ミニ PC が Linux の場合は、同じ内容を systemd タイマーで動かします（必要になったら手順を追加します）。

#### GitHub について

GitHub は自動テスト（`.github/workflows/tests.yml`）だけに使います。以前 Bot 用に登録した Secret・Variable（`DISCORD_BOT_TOKEN` など）は不要なので、削除して構いません。

### 5. Mac（予備系）

launchd に登録し、3 分ごとに起動します。

```bash
cd ~/Documents/DiscordBot_achichi
./deploy/mac/install.sh
```

起動のたびに、次のどちらかだけを行います（どちらも不要なら状態を 1 回読んで終了）。

- 主系（Windows）が `FALLBACK_AFTER_MINUTES`（15 分）以上成功していない → 全体の確認を代行
- Mac に Cookie が入っている → `MEMBER_CHECK_MINUTES`（10 分）ごとにメン限投稿を確認（主系が正常でも行う。主系にも動く Cookie がある場合は省略）

補足:

- アプリは `~/Library/Application Support/achichi-notifier/` にコピーして動かします。`~/Documents` 配下は macOS のプライバシー保護（TCC）により、launchd から読めないためです。
- メン限投稿の Cookie は、Mac でも「Bot 用 Firefox」がおすすめです（[6.](#6-メン限投稿用の-cookie自宅の-pc-にだけ置く) の「Mac も Bot 用 Firefox にする」）。
- **コード・`.env`・Cookie を変更したら、もう一度 `install.sh` を実行**してください。
- コードを更新するときは、**Windows と Mac の両方を同じ版に**してください（Windows: `git pull` → `install.ps1`、Mac: `install.sh`）。版が違うと、古い版が新しい版の記録（保留中のメン限投稿など）を消してしまうことがあります。
- **スリープ中は止まります。** メン限投稿はスリープ中には検知されず、復帰後に見つけたものを通知します（投稿から `MAX_AGE_HOURS`＝72 時間以内のもの）。

ログの確認:

```bash
tail -f ~/Library/Application\ Support/achichi-notifier/notifier.log
```

今すぐ 1 回実行する:

```bash
launchctl kickstart gui/$(id -u)/com.achichi.notifier
```

停止・削除（`PURGE=1` を付けるとアプリ本体と Cookie のコピーも削除）:

```bash
./deploy/mac/uninstall.sh
PURGE=1 ./deploy/mac/uninstall.sh
```

Windows を使わず Mac だけで運用する場合（Mac を主系にする）:

```bash
ROLE=primary ./deploy/mac/install.sh
```

### 6. メン限投稿用の Cookie（自宅の PC にだけ置く）

ログアウト状態の投稿タブにはメン限投稿が表示されません。検知するには、**メンバー加入済みアカウント**の Cookie（ログイン情報）を Netscape 形式の `cookies.txt` で書き出し、**自宅の PC にだけ**入れます。

- **おすすめは主系の Windows に入れる**ことです。常時動いているので、24 時間メン限投稿を検知できます。
- Mac にも入れておくと、Windows が止まったときや Windows の Cookie が失効したときに Mac が代わりに確認します。Mac の Cookie が使えるかは、Mac が 1 日 1 回だけ自分で点検します。
- **Windows 用と Mac 用は、それぞれ別のシークレットウィンドウで書き出してください**（別のセッションになり、片方が失効してももう片方が残ります。同じファイルを両方に入れると、失効も同時に起きます）。
- GitHub などのクラウドには置かないでください。

#### おすすめ: 「Bot 用 Firefox」（書き出し不要・Windows と Mac）

Bot 専用の Firefox プロファイルに一度ログインしておくと、Bot が**毎回そこから最新の Cookie を読みます**。さらに毎日 1 回、画面を出さずにその Firefox で YouTube を開き、ブラウザ自身にログイン状態を更新させます。Cookie の書き出しは不要になります（Chrome から書き出した Cookie が数時間で切れたのは、Chrome が Cookie を PC に結び付ける仕組みのためで、Firefox にはこの仕組みがありません）。

1. PowerShell で（リモートからではなく、その PC で）:

   ```powershell
   cd $HOME\achichi-notifier
   git pull
   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\install.ps1 -FirefoxProfile
   ```

2. スタートメニューの **「achichi-notifier YouTube login」** を開く（初回はインストールのときに自動で開きます）。**通常ウィンドウ**（プライベートではない）で、メンバー加入済みのアカウントで YouTube にログインし、チャンネルに「メンバー特典」と出ることを確かめたら、**ログアウトせずにメニューから Firefox を終了**します。パスワードは保存しないでください。
3. 確認する（「Cookie の取得元: Bot 用 Firefox プロファイル」「ログイン状態=True」「メンバー」と出れば OK）:

   ```powershell
   & "$env:LOCALAPPDATA\achichi-notifier\venv\Scripts\python.exe" -m achichi_notifier --env-file "$env:LOCALAPPDATA\achichi-notifier\.env" check
   ```

4. 毎日の更新を 1 回試す: `Start-ScheduledTask -TaskName achichi-notifier-browser`（約 3 分後に `%LOCALAPPDATA%\achichi-notifier\browser-refresh.log` に結果が出ます）
5. 以前の `cookies.txt` は不要になるので、`%LOCALAPPDATA%\achichi-notifier\cookies.txt` を削除し、Google アカウントの「お使いのデバイス」で古いセッションをログアウトします。

注意:

- このプロファイルには YouTube だけでなく **Google アカウント全体のログイン状態**が入ります。本人だけが読める場所（`%LOCALAPPDATA%\achichi-notifier\firefox-profile`）に置いていますが、**このプロファイルで普段のブラウジングはしない**でください。**ほかの PC にコピーしない**でください（Mac は Mac で別にログインします。別のセッションになるので、片方が切れてももう片方が残ります）。
- 本当にログインが切れたとき（ログアウト・パスワード変更など）は #管理 に警告が届きます。手順 2 をもう一度行えば、5 分以内に自動で戻ります。

##### Mac も Bot 用 Firefox にする

Windows が止まったときに Mac がメン限投稿まで代わりに確認できるよう、Mac にも同じ仕組みを入れられます（Mac は Mac で別にログインします）。

1. Firefox を入れる（まだなら）: `brew install --cask firefox`
2. インストールする（一度付ければ、次からは付けなくても Bot 用 Firefox を使い続けます）:

   ```bash
   cd ~/Documents/DiscordBot_achichi
   FIREFOX_PROFILE=1 ./deploy/mac/install.sh
   ```

3. 自動で開く Firefox（あとから開くときは、ホームの「アプリケーション」にある **「achichi-notifier YouTube login」**。Spotlight で「achichi」でも出ます）で、メンバー加入済みのアカウントで YouTube にログインし、**ログアウトせずにメニューから Firefox を終了**します。初回だけ「インターネットからダウンロードされたアプリケーションです」と出たら「開く」を選びます。パスワードは保存しないでください。
4. 確認する: `cd ~/Library/Application\ Support/achichi-notifier && ./venv/bin/python -m achichi_notifier check`
5. 毎日の更新（既定 5:30、`REFRESH_AT=HH:MM` で変更。スリープ中なら起きたときに実行）を 1 回試す: `launchctl kickstart gui/$(id -u)/com.achichi.notifier.browser`（約 3 分後に `~/Library/Application Support/achichi-notifier/browser-refresh.log` に結果が出ます）
6. 以前の `cookies.txt`（`~/Library/Application Support/achichi-notifier/cookies.txt` と `~/Documents/DiscordBot_achichi/cookies.txt`）は使われなくなるので削除します。

やめるときは `NO_FIREFOX_PROFILE=1 ./deploy/mac/install.sh`（フォルダは残ります）。

#### 従来の方法: cookies.txt を書き出す

> ⚠️ **Cookie はアカウントへのログイン権限そのもの**です。中身をチャット・Issue・Discord・AI への質問・スクリーンショットに**絶対に貼らないでください**。ファイルの共有・コミットもしないでください。

#### 書き出し方（Chrome）

1. Chrome ウェブストアで **「Get cookies.txt LOCALLY」** を追加する
   - ID が `cclelndahbckbenkjhflpdbgdldlbecc`、ソースが `github.com/kairi003` のものです。
   - 名前が **「Get cookies.txt」だけ**（LOCALLY が付かない）の拡張機能が入っていたら削除してください（過去に問題が報告された別物です）。
2. アドレスバーに `chrome://extensions/?id=cclelndahbckbenkjhflpdbgdldlbecc` と入れて開き、**「シークレット モードでの実行を許可」** を ON にする
3. 開いているシークレットウィンドウを**すべて閉じ**、新しいシークレットウィンドウを開く（Mac: ⌘⇧N、Windows: Ctrl+Shift+N）
4. YouTube に **メンバー加入済みのアカウント**でログインする
5. **同じタブ**で <https://www.youtube.com/robots.txt> を開く（YouTube の画面を開いたままだと書き出し中に Cookie が更新されるため）
6. 拡張機能のアイコンをクリックし、形式が **Netscape** になっていることを確認して **「Export」** を押す（「Export All Cookies」は全サイトのログイン情報が入るので使わない）。ダウンロードフォルダに `www.youtube.com_cookies.txt` として保存されます。
7. **ログアウトせずに**ウィンドウを閉じる。そのセッションは二度と開かない（ログアウトしたり使い続けたりすると、書き出した Cookie が無効になります）

Chrome で書き出した Cookie が数時間で失効してしまう場合は、Firefox で試してください。アドオン **「cookies.txt」（作者: Lennon Hill）** を入れ、アドオンの管理で **「プライベートウィンドウでの実行」を許可**し、プライベートウィンドウ（⌘⇧P）で同じ手順を行います（書き出すのは今開いているサイトの Cookie だけ。全サイト分は書き出さない）。

#### Windows に入れる

書き出したファイルを、[4.](#4-windows-pc主系) で `git clone` したフォルダに `cookies.txt` という名前で置き、`install.ps1` を再実行します（PowerShell）。

```powershell
cd $HOME\achichi-notifier
Move-Item $HOME\Downloads\www.youtube.com_cookies.txt .\cookies.txt
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\install.ps1
Remove-Item .\cookies.txt    # アプリ側にコピーされたので元は削除
```

書き出しは Windows の Chrome で行うのがおすすめです（上の「書き出し方」と同じ手順。シークレットウィンドウは Ctrl+Shift+N）。ファイルを PC 間で移す場合は、チャット・メール・クラウドストレージは経由しないでください。

#### Mac に入れる

保存されたファイル名が `www.youtube.com_cookies.txt` と違う場合（Firefox や、同名ファイルがあって `(1)` が付いた場合など）は、コマンドのファイル名を読み替えてください。

```bash
install -m 600 ~/Downloads/www.youtube.com_cookies.txt ~/Documents/DiscordBot_achichi/cookies.txt && rm ~/Downloads/www.youtube.com_cookies.txt
cd ~/Documents/DiscordBot_achichi
./deploy/mac/install.sh
```

- `install.sh` が Cookie を `~/Library/Application Support/achichi-notifier/cookies.txt`（本人だけ読める権限）にコピーします。**コピー後は `~/Documents/DiscordBot_achichi/cookies.txt` を削除して構いません**（iCloud の「デスクトップと書類」同期が ON だと、`~/Documents` は iCloud にアップロードされます）。
  ```bash
  rm ~/Documents/DiscordBot_achichi/cookies.txt
  ```
- `~/Documents` を経由したくない場合は、ダウンロードしたファイルを直接指定できます: `COOKIES=~/Downloads/www.youtube.com_cookies.txt ./deploy/mac/install.sh`（終わったら元ファイルを削除）
- 次回以降、リポジトリに `cookies.txt` がなくても `install.sh` はコピー済みの Cookie を使い続けます。Cookie をやめるときは `rm ~/Library/Application\ Support/achichi-notifier/cookies.txt` してから `install.sh` を再実行します。
- リポジトリ直下に別名の Cookie ファイル（`www.youtube.com_cookies.txt` など）が残っていると、`install.sh` が警告します。
- 書き出したファイルのうち `youtube.com` 以外のドメインの行は無視されます。有効期限が `0` の行はセッション Cookie として扱います。
- 以前の手順で `.env` に `YOUTUBE_COOKIES_FILE=./cookies.txt` を書いていた場合は、その行を削除してください（Mac 用の設定は `install.sh` が自動で書き込みます）。

確認（❌ が出なければ OK）:

```bash
cd ~/Library/Application\ Support/achichi-notifier && ./venv/bin/python -m achichi_notifier check
```

#### 作り直す（更新・漏れたかもしれないとき）

1. 上の「書き出し方」と「Windows に入れる」「Mac に入れる」をもう一度行う（`install.ps1`／`install.sh` の再実行で、新しい Cookie に上書きされます）
2. [Google アカウント](https://myaccount.google.com/device-activity) **> セキュリティ > お使いのデバイス** で、**古いほうのセッション**をログアウトさせる（ファイルを消すだけでは無効になりません）

Google アカウントのパスワードを変更すると、すべてのセッションがログアウトされます（Bot の Cookie も無効になるので、書き出し直してください）。

#### #管理 に届く Cookie の警告

Cookie に問題があっても、**動画・公開投稿の通知は止まりません**。メン限投稿の確認だけが止まり、状態保存チャンネル（#管理）に「⚠️ メン限投稿のチェックが止まっています（主系の PC / Mac（予備系））」という警告が届きます（実行場所ごとに最大 1 日 1 回）。括弧内が直す対象です。

| 警告の内容 | 原因 | 対処 |
|---|---|---|
| Cookie を読み込めません | ファイルがない・壊れている・YouTube のログイン情報が入っていない | 書き出し直して、その PC で `install.ps1`／`install.sh` を再実行 |
| ログイン状態になりません | Cookie の失効（ログアウト・パスワード変更・時間切れなど） | 書き出し直して `install.ps1`／`install.sh` を再実行 |
| Bot 用 Firefox プロファイルから…取得できません（6 回続いたときだけ） | Bot 用 Firefox で未ログイン・ログアウト、または読み取りの一時的な失敗 | 「achichi-notifier YouTube login」を開いてログインし、メニューから終了 |
| Bot 用 Firefox の毎日の自動更新が…失敗しています | Firefox がない・起動できない | `browser-refresh.log` を確認。手動で `Start-ScheduledTask -TaskName achichi-notifier-browser` |
| Bot 用 Firefox が…日続けて「使用中」 | ログイン用ショートカットで開いた Firefox を閉じ忘れている、または Firefox が終了できずに残っている | Bot 用 Firefox を閉じる。見当たらなければタスク マネージャーで firefox.exe を終了するか再起動 |
| 送り先「〇〇」に通知を送れませんでした | 送り先（main を含む）の権限不足、または Discord の一時的なエラー | 一時的なエラーなら自動で送り直します。ほかの送り先に届いていれば、その送り先にだけ最初の失敗から最大 2 時間（過ぎると下の「打ち切りました」が届く）。どの送り先にも届いていなければ、届くまで毎回すべての送り先へ（公開から、配信は開始予定・終了の時刻から `MAX_AGE_HOURS` 時間を過ぎたものは送らない。配信中は届くまで続ける）。権限なら `dest check 〇〇` |
| 送り先「〇〇」に次の通知を届けられず、送り直しを打ち切りました | 最初の失敗から 2 時間たっても届かなかった（PC が止まっていた場合を含む）、または途中で権限を失った | 表示されたリンクを必要に応じて手動で投稿。権限は `dest check 〇〇` |
| ログインできていますが、メンバーではありません | 書き出したアカウントのメンバーシップが切れた（チャンネルのヘッダーが「メンバー特典」ではなく「メンバーになる」になっている）、または別アカウントで書き出した | メンバーシップを確認し、加入中のアカウントで書き出し直す |

---

## 別のサーバーにも通知する（送り先の追加）

> **先に Windows と Mac の両方を最新版にしてください**（Windows: `git pull` → `install.ps1`、Mac: `./deploy/mac/install.sh`）。古い版の PC は追加の送り先を知らないので、その PC が通知した分は main にしか届きません（`dest list` / `dest add` で古い版が動いていれば警告が出ます）。

`.env` のチャンネルは「main」という送り先です。ほかのサーバーへは、**ターミナルからコマンドで送り先を追加**します。送り先の一覧は #管理 の共有状態に保存されるので、Mac で追加すれば Windows の主系も次の確認（5 分以内）から送ります。ファイルの編集や `install` のやり直しは不要です。

1. そのサーバーに Bot を招待する（「1. Discord Bot を作る」と同じ招待 URL。招待には、そのサーバーの「サーバー管理」権限が必要です）。非公開チャンネルなら、Bot に「見る・送信・埋め込みリンク・メッセージ履歴を読む」を付けます。
2. 通知を流したいチャンネルの ID をコピーする（開発者モードで右クリック → ID をコピー）
3. Mac のターミナルで追加する（Bot がそのチャンネルを見られることを確認してから登録します）

```bash
cd ~/Documents/DiscordBot_achichi
uv run python -m achichi_notifier dest add bigserver --channel 123456789012345678
```

よく使うオプション:

| オプション | 意味 |
|---|---|
| `--live-channel ID` など | 種類ごとに別のチャンネルへ（`--video-channel` `--short-channel` `--live-channel` `--post-channel`） |
| `--kinds video,live` | 送る種類を絞る（`video` `short` `live` `post` `member_post` `collab` `thumbnail` `title` `chat` `member_post_edit`。省略時は `collab` 以外すべて。`collab` は `watch` で登録したほかのチャンネルの配信の開始通知、`thumbnail` はサムネイル変更の通知、`title` はタイトル変更の通知、`chat` は `chat` で登録したチャット欄のこのチャンネルの書き込み、`member_post_edit` はメン限投稿の編集の通知で、`member_post` も受け取る送り先にだけ届きます。`edit_lines` は種類ではなく、`member_post_edit` の通知に本文の変わった行番号を付ける指定で、省略時には入りません（main にも付きません）。`schedule` はフリーチャットの枠のサムネイル（予定表）の更新の通知で、試験中のため省略時には入らず、main にも送りません。`milestone` は `milestone` で登録した動画の再生回数の節目の通知、`forecast` はその達成の予想（1 日 1 回・通知音なし）で、`forecast` は試験中のため省略時には入らず、main にも送りません） |
| `--mention-live '<@&ロールID>'` | 種類ごとのメンション（`--mention-video` `--mention-short` `--mention-live` `--mention-post` `--mention-member-post` `--mention-collab` `--mention-thumbnail` `--mention-title` `--mention-chat` `--mention-member-post-edit` `--mention-schedule` `--mention-milestone` `--mention-forecast`。`member_post` は `post` の、`collab` は `live` のメンションを、自分の指定がなければ使います） |

同じ名前でもう一度 `add` すると更新されます。**チャンネルは毎回指定した分だけ**になり（前に付けた `--live-channel` なども、もう一度書かないと外れます）、**種類・メンション・停止中かどうかは指定しなければ前のまま**です。メンションを消すときは `--clear-mentions` を付けます。実行後に保存された内容が表示されます。

`thumbnail` `title` `chat` を既定に加える前（2026-12-02 まで）や、`member_post_edit` を既定に加える前（2026-12-07 まで）、`milestone` を既定に加える前（2026-12-17 まで）に追加した送り先、また `--kinds` を指定して追加した送り先は、保存した種類のままです。受け取るようにするには、それらの種類を `--kinds` に加えて `add` し直します。

2 つの送り先が同じチャンネルを指している場合、そのチャンネルには 1 回だけ送り、メンションはまとめて付けます。そのほかの操作:

```bash
uv run python -m achichi_notifier dest list                       # 一覧
uv run python -m achichi_notifier dest check bigserver --send-test # 権限の確認とテスト送信
uv run python -m achichi_notifier dest disable bigserver          # 一時停止（enable で再開）
uv run python -m achichi_notifier dest remove bigserver           # 削除
uv run python -m achichi_notifier preview --send --dest bigserver # 見た目の確認（メンションなし。通知音・プッシュ通知は鳴ります）
```

- 1 つの送り先に送れなくても、ほかの送り先には届きます（#管理 に「送り先「〇〇」に通知を送れませんでした」と届きます）。
  - Discord 側の一時的なエラー（混雑・障害）なら、**送れなかった送り先にだけ**、最初の失敗から 2 時間のあいだ 5 分ごとに送り直します。すでに届いた送り先に二重に届くことはありません。2 時間を過ぎても届いていなければ、#管理 にリンクを知らせて打ち切ります（その間 PC がスリープなどで止まっていた場合は、送り直しが 1 回もできずに打ち切ることがあります）。
  - 権限不足など一時的でないエラーは送り直しません（Bot の招待とチャンネルの権限を確認してください）。
  - **どの送り先にも送れなかった通知**は、次の確認でもう一度すべての送り先に送ります。
- 追加の送り先だけが送れない場合は、主系の PC は「正常」のままです（Mac の予備系が代わりに動き出すことはありません）。
- 大きなサーバーでメン限投稿のリンクを流したくない場合は、`--kinds` から `member_post` を外してください。メン限投稿の編集の通知（`member_post_edit`）もメン限投稿へのリンクなので、`member_post` を外した送り先には `--kinds` に書いてあっても送りません。

## 緊急停止・Bot の投稿を消す

> **先に Windows と Mac の両方を最新版にしてください**。古い版の PC は止める仕組みを知らないので、止めても送ります（`stop` / `status` で古い版の PC があれば警告が出ます）。

### Bot を止める

Bot がおかしな通知を送り続けるなど、すぐ止めたいとき:

| | 止める | 再開する |
|---|---|---|
| **Mac のターミナル** | `uv run python -m achichi_notifier stop --reason "二重通知"`（`--reason` は任意のメモ） | `uv run python -m achichi_notifier resume` |
| **スマホ** | #管理 の最近のメッセージ（直近 100 件のどれでも）に 🛑 のリアクションを付ける | 🛑 を外す（`stop` で止めた場合は #管理 の「⏸ Bot を止めています」を削除） |

`uv run python -m achichi_notifier status` で、止まっているか・各 PC が止める仕組みに対応しているか・止めていた間に送らなかった通知（直近 7 日）を確認できます。

- `stop` は #管理 に「⏸ Bot を止めています」を書き込みます。Windows（主系）も Mac（予備系）も、送る直前に毎回 #管理 を見て、このメッセージか 🛑 があれば **Discord に何も送りません**（通知・送り直し・#管理 への警告もすべて）。止めてから最初の確認（主系は 5 分ごと）で止まります。その瞬間に送信中の回は止まりません。
- 止めている間も YouTube の確認は続け、見つかった新着は「通知済み」として記録します。**再開しても送りません**（何時間も前の「配信が始まりました」が後から届くのを防ぐため）。`resume` と `status` に一覧が出るので、必要なら手動で共有してください。送り直し待ちの通知も止めている間は送らず、最初の失敗から 2 時間を過ぎていれば打ち切って #管理 に知らせます。
- 一部の送り先だけ止めたいときは `dest disable 名前` を使います。
- それでも止まらないとき（最終手段）: Discord で Bot の送信権限を外すかサーバーからキックする、または Developer Portal で Bot のトークンをリセットします（リセットした場合は両方の PC の `.env` のトークンを差し替えるまで動きません）。

### Bot の投稿を消す

Bot が自分で送ったメッセージだけを消します（人や他の Bot の投稿は消しません。Bot に「メッセージの管理」権限は要りません）。#管理 と状態ファイルのメッセージは対象外です。

```bash
uv run python -m achichi_notifier delete --since 1h                # 直近 1 時間の Bot の投稿を一覧（まだ消さない）
uv run python -m achichi_notifier delete --url 'https://www.youtube.com/watch?v=XXXXXXXXXXX'  # その動画の通知を一覧
uv run python -m achichi_notifier delete --last 3 --dest bigserver  # その送り先の新しい 3 件を一覧
```

- **`--yes` を付けない限り、一覧を表示するだけ**です。一覧の最後に「この一覧のメッセージだけを消すコマンド」（`--ids=… --yes` 付き）が出るので、それを実行すると消えます。一覧に出ていないメッセージ（そのあとに Bot が送った分など）は消しません。
- 範囲は `--since`（`30m`・`2h`・`1d`）・`--last`（条件に合うものの新しい順に N 件。複数のチャンネルをまとめて数えます）・`--url`（動画・投稿の URL か ID）のどれかが必須です。組み合わせると、`--since` と `--url` の両方に合うものの中から `--last` 件、のように絞り込みます。
- `--dest` も `--channel` も省くと、すべての送り先（停止中の送り先も含む）が対象です。`dest remove` した送り先のチャンネルは `--channel チャンネルID` で指定します（`--channel` だけを付けると、そのチャンネルだけが対象）。各チャンネルの直近 1000 件まで見ます。
- 本物の通知を消すと、そのチャンネルへの送り直し待ちも取り消します。確実にするには、先に `stop` してから消してください（動いている最中の確認が、取り消す前に送り直すことがあるため）。
- URL に `?` が入るので、zsh では `'...'` で囲んでください。

## コマンド一覧

| コマンド | 内容 |
|---|---|
| `run --role primary` | 1 回確認して新着を投稿（主系の PC 用） |
| `run --role fallback` | 主系が `FALLBACK_AFTER_MINUTES` 以上止まっているときは全体を確認。Cookie があれば `MEMBER_CHECK_MINUTES` ごとにメン限投稿を確認（Mac 用） |
| `run --dry-run --state-file /tmp/achichi-test-state.json` | 投稿せずに表示するだけ。状態はリポジトリの外の一時ファイルに保存し、Discord の状態には触れない |
| `preview [--send] [--dest 名前] [--only 種類] [--silent]` | 種類ごとの最新 1 件を通知の見た目で表示／送信（配信は立っている枠・配信中のみ、フリーチャットなどは除く。フリーチャットの枠の今のサムネイルは予定表として。メンションなしで送信。`--only schedule` などで種類を絞り、`--silent` で通知音・プッシュなし。`--only milestone` は最新の動画が超えたきりのよい再生回数で、`--only forecast` は登録した動画の今の予想で表示。古い版の Bot が動いている間は送らない） |
| `check` | ゲートウェイログイン・権限（追加した送り先も含む）・YouTube・Cookie を確認（止めている間はその旨も表示） |
| `dest list/add/remove/enable/disable/check` | 通知の送り先を管理（[上記](#別のサーバーにも通知する送り先の追加)） |
| `stop [--reason メモ]` / `resume` / `status` | 緊急停止・再開・止まっているかの確認（[上記](#緊急停止bot-の投稿を消す)。スマホからは #管理 に 🛑） |
| `delete --since 1h` など | Bot 自身の投稿を一覧（`--last N` `--url URL` `--dest 名前` `--channel ID`）。一覧の最後に出る `--until … --yes` 付きのコマンドで削除 |
| `watch <URL>` / `watch --list` / `watch --remove <URL>` | ほかのチャンネルの配信（コラボなど）の開始通知を登録・一覧・取り消し（[上記](#仕組み)） |
| `post-edits [<通知のリンク>]` | メン限投稿の編集で変わったところ（本文の差分など）を表示。Bot を動かしている PC の手元の記録から読むので、その PC で実行（メン限の内容を表示します。Discord には送りません。[上記](#仕組み)） |
| `milestone <URL>... [--views 200万]` / `milestone --list` / `milestone --remove <URL>` | 動画の再生回数の節目の通知を登録・一覧（今の再生回数と達成の予想）・取り消し（[上記](#仕組み)） |
| `chat <URL>` / `chat --list` / `chat --log [--limit N] [URL]` / `chat --remove <URL>` | チャット欄のこのチャンネルの書き込みと固定メッセージの記録を登録・一覧・表示・取り消し（Discord へはすべての送り先に送る。[上記](#仕組み)） |

すべて `uv run python -m achichi_notifier <コマンド>` の形で実行します。

## 設定（環境変数）

`.env.example` を参照してください。主なもの:

- `DISCORD_CHANNEL_ID_{VIDEO,SHORT,LIVE,POST}`: 種類ごとに通知先を分ける
- `MENTION_{VIDEO,SHORT,LIVE,POST,MEMBER_POST}`: 種類ごとのメンション（例: `<@&ロールID>`）
- `YOUTUBE_COOKIES_FILE`: Cookie ファイルの場所（`install.ps1`／`install.sh` が自動で設定）
- `YOUTUBE_COOKIES_B64`: （非推奨）Cookie の中身を環境変数で渡す場合。base64 でも cookies.txt のテキストのままでも可。`YOUTUBE_COOKIES_FILE` があればそちらが優先
- `FALLBACK_AFTER_MINUTES`（既定 15）: 予備系（Mac）が全体の確認を代行し始めるまでの猶予。`0` にすると常に両方が動く
- `MEMBER_CHECK_MINUTES`（既定 10）: Mac がメン限投稿を確認する間隔（Cookie があるときだけ。実際は launchd の起動間隔 3 分単位）
- `MAX_AGE_HOURS`（既定 72）: これより古いものは初めて見つけても通知しない
- `THUMB_DIR`（既定: .env と同じフォルダの `thumbs`）: サムネイル変更の通知で使う「変更前」の画像を保存する場所
- `POST_ARCHIVE_FILE`（既定: .env と同じフォルダの `member_post_versions.json`）: `post-edits` で使う、メン限投稿の文面の手元の記録（その PC だけ）
- `YOUTUBE_API_KEY`: YouTube Data API v3 のキー。`milestone` の再生回数だけに使います（無ければ視聴ページで読みます）。公開リポジトリには入れず、Bot を動かす PC の `.env` にだけ書きます
- `EXCLUDE_LIVE_TITLES`（既定 `フリーチャット|フリチャ|ふりーちゃっと|free[\s_-]*chat`）: タイトルがこの正規表現に当てはまる配信は通知しない。タイトルはそのままの形と NFKC 正規化した形（半角カナ→全角、全角英数・記号→半角）の両方で照合し、大文字・小文字は区別しない。枠のタイトルの一部をそのまま貼り付けても効く。表記ゆれまで拾いたいときは、パターンを半角英数と全角カナで書く。`none` で除外なし。空のタイトルにも当てはまるパターン（末尾の `|` など）はエラー

## 既知の制約

- YouTube の公開ページ（HTML 内の JSON）を解析しているため、YouTube 側の仕様変更で動かなくなる可能性があります。テスト（`uv run pytest`）は構造の想定を固定したものです。
- 視聴ページで YouTube にボット確認を求められた場合は、タブ一覧の情報（「配信予定」「ライブ」バッジ）で種類を判定するため通知は届きますが、開始予定時刻が付かないことがあります（自宅回線ではまれです）。
- 投稿の正確な投稿時刻は取得できないため、「5 時間前」などの表示をそのまま添えています。
- メン限投稿は、Cookie を入れた PC が起動している間しか検知できません。
- メン限投稿の判定は安全側に倒しているため、ログイン時だけ一時的に見えた公開投稿が「メン限（リンクのみ）」として通知されることがあります。実際のメン限投稿が届くまで、本番での動作は未検証です。

## 開発

```bash
uv run pytest
```

GitHub に push すると、同じテストが GitHub Actions でも自動で走ります（Bot は動きません）。
