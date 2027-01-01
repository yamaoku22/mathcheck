# Portfolio Rebalancer

保有銘柄と目標比率から「何を何株売買すればよいか」を計算し、1ページのPDFにまとめます。
計算はすべて通常のコードで行い、AIの推測も通信も使いません。

```bash
pip install -r requirements.txt   # Python 3.11以上
python rebalance.py examples/us_etf.csv --pdf rebalance_plan.pdf
```

## 入力CSV

| 列 | 内容 |
|---|---|
| `ticker` | 銘柄コード。現金は `CASH` |
| `target` | 目標比率(%)。合計は100 |
| `price` | 現在の価格(`CASH` は不要) |
| `shares` または `value` | 保有数量か評価額のどちらか(`CASH` は `value`) |
| `name`, `lot` | 任意。表示名と売買単位(既定1。日本株は100、端数可なら0.001など) |

価格は自分で入力します。通貨は1種類に揃えてください。

## オプション

- `--deposit 1000` 追加で入金する額
- `--band 5` ズレが5%ポイント未満の銘柄は触らない
- `--no-sell` 売却せず、買いだけで近づける
- `--currency ¥` 通貨記号

手数料・税金・約定価格のずれは計算に含みません。投資助言ではありません。

テスト: `pip install pytest && pytest`
