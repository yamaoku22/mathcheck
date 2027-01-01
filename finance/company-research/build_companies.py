"""Make companies.js, the list behind the search suggestions.

Source: the EDINET code list (Financial Services Agency). Individuals, foreign issuers and
funds are left out. EXTRA adds companies popular with job hunters that do not file there.
Run: python3 build_companies.py EdinetcodeDlInfo.csv
"""
import csv, json, re, sys, unicodedata

# name | reading and other names people type | industry
EXTRA = """
ゴールドマン・サックス証券株式会社|ごーるどまんさっくす goldman sachs gs|外資系証券
モルガン・スタンレーMUFG証券株式会社|もるがんすたんれー morgan stanley mumss|証券
JPモルガン証券株式会社|じぇーぴーもるがん jpmorgan jpm|外資系証券
BofA証券株式会社|ばんくおぶあめりか bofa bank of america メリルリンチ|外資系証券
シティグループ証券株式会社|してぃぐるーぷ citi citigroup|外資系証券
UBS証券株式会社|ゆーびーえす ubs|外資系証券
バークレイズ証券株式会社|ばーくれいず barclays|外資系証券
ドイツ証券株式会社|どいつ deutsche bank ドイツ銀行|外資系証券
BNPパリバ証券株式会社|びーえぬぴーぱりば bnp paribas|外資系証券
ラザードフレール株式会社|らざーど lazard|外資系投資銀行
フーリハン・ローキー株式会社|ふーりはんろーきー houlihan lokey|外資系投資銀行
ブラックロック・ジャパン株式会社|ぶらっくろっく blackrock|資産運用
三菱UFJモルガン・スタンレー証券株式会社|みつびしゆーえふじぇいもるがんすたんれー mums|証券
SMBC日興証券株式会社|えすえむびーしーにっこう smbc nikko|証券
みずほ証券株式会社|みずほしょうけん mizuho|証券
野村證券株式会社|のむらしょうけん nomura 野村証券|証券
大和証券株式会社|だいわしょうけん daiwa|証券
株式会社三菱UFJ銀行|みつびしゆーえふじぇいぎんこう mufg|銀行業
株式会社三井住友銀行|みついすみともぎんこう smbc|銀行業
株式会社みずほ銀行|みずほぎんこう mizuho|銀行業
株式会社日本政策投資銀行|にほんせいさくとうしぎんこう dbj|銀行業
株式会社国際協力銀行|こくさいきょうりょくぎんこう jbic|銀行業
日本銀行|にほんぎんこう にちぎん boj|中央銀行
日本生命保険相互会社|にほんせいめい にっせい|保険業
明治安田生命保険相互会社|めいじやすだせいめい|保険業
住友生命保険相互会社|すみともせいめい|保険業
東京海上日動火災保険株式会社|とうきょうかいじょうにちどう|保険業
マッキンゼー・アンド・カンパニー|まっきんぜー mckinsey|コンサルティング
ボストン コンサルティング グループ|ぼすとんこんさるてぃんぐ bcg|コンサルティング
ベイン・アンド・カンパニー|べいん bain|コンサルティング
A.T. カーニー株式会社|えーてぃーかーにー kearney|コンサルティング
株式会社ローランド・ベルガー|ろーらんどべるがー roland berger|コンサルティング
アクセンチュア株式会社|あくせんちゅあ accenture|コンサルティング
デロイト トーマツ コンサルティング合同会社|でろいととーまつ deloitte dtc|コンサルティング
PwCコンサルティング合同会社|ぴーだぶりゅーしー pwc|コンサルティング
EYストラテジー・アンド・コンサルティング株式会社|いーわい ey|コンサルティング
KPMGコンサルティング株式会社|けーぴーえむじー kpmg|コンサルティング
株式会社KPMG FAS|けーぴーえむじーふぁす kpmg|M&A助言
アビームコンサルティング株式会社|あびーむ abeam|コンサルティング
株式会社経営共創基盤|けいえいきょうそうきばん igpi|コンサルティング
グーグル合同会社|ぐーぐる google|IT
アマゾンジャパン合同会社|あまぞん amazon|IT、通販
アマゾン ウェブ サービス ジャパン合同会社|あまぞんうぇぶさーびす aws|IT
日本マイクロソフト株式会社|まいくろそふと microsoft|IT
Apple Japan合同会社|あっぷる apple|IT
日本アイ・ビー・エム株式会社|あいびーえむ ibm|IT
株式会社セールスフォース・ジャパン|せーるすふぉーす salesforce|IT
P&Gジャパン合同会社|ぴーあんどじー p&g プロクター|日用品
ユニリーバ・ジャパン株式会社|ゆにりーば unilever|日用品
日本ロレアル株式会社|ろれある loreal|化粧品
ネスレ日本株式会社|ねすれ nestle|食品
ジョンソン・エンド・ジョンソン株式会社|じょんそんえんどじょんそん j&j|医療機器
株式会社NTTドコモ|えぬてぃーてぃーどこも docomo|情報・通信業
株式会社NTTデータ|えぬてぃーてぃーでーた ntt data|情報・通信業
LINEヤフーコミュニケーションズ株式会社|らいんやふー line yahoo|情報・通信業
楽天証券株式会社|らくてんしょうけん|証券
株式会社ジェーシービー|じぇーしーびー jcb|その他金融業
株式会社JTB|じぇーてぃーびー jtb|旅行
株式会社ジェイアール東日本企画|じぇいあーるひがしにほんきかく jeki|広告
株式会社電通|でんつう dentsu|広告
株式会社博報堂|はくほうどう hakuhodo|広告
株式会社ファーストリテイリング|ゆにくろ uniqlo gu|小売業
株式会社オリエンタルランド|でぃずにー disney tdl|サービス業
株式会社講談社|こうだんしゃ|出版
株式会社集英社|しゅうえいしゃ|出版
株式会社小学館|しょうがくかん|出版
株式会社KADOKAWA|かどかわ 角川|出版
日本放送協会|にほんほうそうきょうかい nhk えぬえいちけー|放送
株式会社日本経済新聞社|にほんけいざいしんぶんしゃ にっけい 日経|新聞
株式会社朝日新聞社|あさひしんぶんしゃ|新聞
株式会社読売新聞東京本社|よみうりしんぶん|新聞
YKK株式会社|わいけいけい ykk|非鉄・金属製品
株式会社ロッテ|ろって lotte|食品
株式会社良品計画|むじるしりょうひん 無印良品 muji|小売業
株式会社ニトリ|にとり nitori|小売業
株式会社セブン-イレブン・ジャパン|せぶんいれぶん seven eleven|小売業
株式会社ローソン|ろーそん lawson|小売業
株式会社ファミリーマート|ふぁみりーまーと familymart|小売業
全日本空輸株式会社|ぜんにほんくうゆ ana えーえぬえー|空運業
日本航空株式会社|にほんこうくう jal じゃる|空運業
森ビル株式会社|もりびる mori building|不動産業
トヨタ自動車株式会社|とよた toyota|輸送用機器
株式会社メルカリ|めるかり mercari|情報・通信業
"""

def nfkc(s): return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s)).strip()
def hira(s): return "".join(chr(ord(c) - 96) if "ァ" <= c <= "ヶ" else c for c in s)
def key(s): return re.sub(r"(株式|有限|合同|相互)会社|かぶしき[がか]いしゃ|[\s・&.,'’\-‐–()]", "", hira(nfkc(s).lower()))

def main(path):
    with open(path, encoding="cp932", errors="replace", newline="") as f:
        rows = list(csv.reader(f))
    asof, head, body = rows[0][1], rows[1], rows[2:]
    out = {}
    for r in body:
        d = dict(zip(head, r))
        kind, status, name = d["提出者種別"], d["上場区分"], nfkc(d["提出者名"])
        if not kind.startswith("内国法人") or not re.search("株式会社|相互会社", name) and status != "上場":
            continue
        if re.search("投資法人|投資信託|特定目的|持株会$", name):
            continue
        name = re.sub(r"(株式会社) | (株式会社)", r"\1\2", name)
        eng = re.sub(r"\b(co|ltd|inc|corp|corporation|company|limited|kabushiki|kaisha|the)\b", "", nfkc(d["提出者名（英字）"]).lower()) if status == "上場" else ""
        industry = nfkc(d["提出者業種"])
        industry = "" if industry.startswith(("内国法人", "外国")) else industry
        out[key(name)] = [name, key(d["提出者名（ヨミ）"]), key(eng), industry, d["証券コード"][:4] if status == "上場" else "", {"上場": 1}.get(status, 2 if status else 3)]
    for line in EXTRA.strip().splitlines():
        name, words, industry = line.split("|")
        k, old = key(name), None
        old = out.get(k)
        words = " ".join(key(w) for w in words.split(" "))
        if old: old[2] = (old[2] + " " + words).strip(); old[5] = min(old[5], 1)
        else: out[k] = [name, "", words, industry, "", 1]
    items = sorted(out.values(), key=lambda x: (x[5], len(x[0]), x[0]))
    text = "\n".join("\t".join(map(str, x)) for x in items)
    with open("companies.js", "w", encoding="utf-8") as f:
        f.write(f"// Made by build_companies.py from the EDINET code list, {asof}\nself.COMPANIES={json.dumps(text, ensure_ascii=False)};\n")
    print(len(items), asof, sum(x[5] == 1 for x in items))

if __name__ == "__main__":
    main(sys.argv[1])
