# 現状所見 — noogenesis（2026-12-12）

記録日: 2026-12-12
**注記**: AGENTS.md の作法（専用ブランチ＋PR）に従い、outbox lock 修正の
upstream PR に同梱して `docs/results/` へ掲載。集計と所見のみ（秘密・生データなし）。

## 結論

3repo共通の型「部品は使えるが運用の輪が閉じていなかった」が最も濃く出たのがここ。
Go部品は堅い（テスト・selftest 合格、依存ゼロ）が運用系は未完成で、認知系は
単純ベースラインに勝てていない。現状は shadow のみ deployed/measured で、
権威化（既存 watchdog/patrol の置換）は未成立。

## 実タスク初回結果（2026-12-12）

- 消費者ループ稼働: 5分timer、write-ahead ログ → ack → still_present 照合。
- TTL滞留ゼロ（expired 未ack の滞留が解消）。
- shadow 7日計測開始（判定は計測完了後）。
- outbox lock 欠陥を発見・修正: 保持単位を append 単位に変更し shadow 配備済み。
  配備バイナリは repo HEAD `d23903c` と差分あり。本PRで upstream へ返す。

## 詰まり

- lock 設計欠陥: 保持単位が粗く、競合1回で resident が停止しうる構造だった。
  実際に消費者ループを通して初めて顕在化した。
- `devoutbox ack` が存在しないキーでも rc=0、`pending` がファイル不在でも
  空で rc=0 という癖（消費者側で不在チェックと ack 後照合を追加して回避）。
- F2: systemd StartLimit を正常運転だけで使い切りうる問題は未修正。
  対策方針は 12/14 週次で決定。

## 未解決

- lock 修正 PR のレビュー・マージ判断（maintainer）。
- F2 対策の 12/14 決定。
- shadow 7日計測の判定、障害試験、既存監視との並走比較で見逃し0の確認。
- 認知系（salience 等）の単純ベースライン優位は未実証のまま。

## 次に測る数値

- consumer 実行回数と未ack滞留の最大値（現: 滞留ゼロ）。
- shadow 7日間の見逃し・誤検知件数。
- 配備版と repo HEAD の配備差分（lock修正の取り込み有無）。

## 原則

多少効率が落ちても、基盤を実際に通して詰まりを記録し、知見を repo へ返す。
あんまりにも悪いものは切って、理由を残す。
