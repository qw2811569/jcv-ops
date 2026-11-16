# 行政機關辦公日曆

2026-11-14 至 2026-12-03 含頭尾共 20 天，其中 14 天是行政機關辦公日，6 天是週末；沒有國定假日、補假、調整放假或補班日。官方 CSV 與 PDF 逐日核對一致，這段期間沒有偏離一般週末規則的日期。P4 可用這份 JSON 判斷哪些日期計入寬限天數，但本案不計算個別公司的到期日，也不變更 JC-60 的起算方式。

## 資料與欄位

檔案：[`gov-office-days-2026-11-14_2026-12-03.json`](gov-office-days-2026-11-14_2026-12-03.json)。日期是 `Asia/Taipei` 的曆日，`days` 依日期排序。

- `date`：ISO 日期；`weekday`：星期一至星期日。
- `isOfficeDay`、`isMakeupWorkday`：JSON boolean，不使用字串。
- `reason`：辦公日為 `null`，非辦公日為 `週末`。本區間沒有其他非辦公原因。
- `differsFromWeekendRule`：是否不同於「週一至週五辦公」；本區間全為 `false`。
- `sourceReference.line`：CSV 原件的實體列號，從 1 起算，包含標題列；20 天依序為第 319 至 338 列。`rawIsHoliday` 與 `rawNote` 保留原值。
- `crossCheckReference`：PDF 的頁碼、月份、日期及格底色。第 1 頁十一月、十二月格底色，白色為上班日、粉紅色為放假日，依頁尾圖例判讀。

## 官方原件與交叉核對

主要來源是[政府資料開放平臺的「中華民國政府行政機關辦公日曆表」](https://data.gov.tw/dataset/14718)內的「115年中華民國政府行政機關辦公日曆表」CSV，由行政院人事行政總處提供，資源實際位於 `www.dgpa.gov.tw`。不是交易所休市表，也未使用民間日曆。

第二來源是[人事總處公告](https://www.dgpa.gov.tw/information?uid=30&pid=12573)附件 PDF，公告日期為民國 114 年 6 月 13 日；本次下載的附件路徑位於 `202511`。兩個來源是分別發布的 CSV 與公告 PDF，可以核對格式或轉錄差異；兩者的發布機關相同，不能當作兩個機關各自制定的獨立日曆。

| 原件 | 抓取完成時間（UTC） | SHA256 |
| --- | --- | --- |
| CSV | 2026-11-16T19:15:11Z | `0edd80d368626eb73caa05b6c33400ec9d87691b46834d03936efb91e6a0f00d` |
| PDF，第 1 頁 | 2026-11-16T19:15:23Z | `82eae9afd64589aa47914cfb54e164fd18888dea26aa290db52bce96193c0e63` |

下載 URL、原件類型、時間與雜湊也分別保存在 JSON 的 `source` 與 `crossCheck`。CSV 的 `是否放假` 為 `0` 表示辦公，`2` 表示放假；本區間備註全空白。先讀官方判定，再核對星期及 PDF，不以週末公式替代官方資料。PDF 的 20 個日期格底色全部與 CSV 相符，逐日引用已寫入 JSON。

原件留在本工作樹 `.tmp/ops18/115.csv`、`.tmp/ops18/115.pdf`，不進 Git。資料集標示[政府資料開放授權條款第 1 版](https://data.gov.tw/license)；本衍生資料保留發布機關、資料集網址與原件網址以供引註。原件已知雜湊不代表日後官網不會更新。

## 怎麼重抓與重算核對

在 repo 根目錄執行。所有網頁與原件本次均以 `~/.local/bin/moli` 成功取得，未改用其他抓取方式。日後如逾時，先在同一指令加 `--wait domcontentloaded` 重試一次，再記錄是否需要其他方式。不要把錯誤頁當成 CSV 或 PDF。

```bash
mkdir -p .tmp/ops18
~/.local/bin/moli fetch --dump markdown 'https://data.gov.tw/dataset/14718' > .tmp/ops18/dataset.md
~/.local/bin/moli fetch --dump markdown 'https://www.dgpa.gov.tw/information?uid=30&pid=12573' > .tmp/ops18/announcement.md
~/.local/bin/moli fetch --fail 'https://www.dgpa.gov.tw/FileConversion?filename=dgpa/files/202506/a52331bd-a189-466b-b0f0-cae3062bbf74.csv&nfix=&name=115.csv' > .tmp/ops18/115.csv
date -u +%FT%TZ
~/.local/bin/moli fetch --fail 'https://www.dgpa.gov.tw/FileConversion?filename=dgpa/files/202511/1d88999f-f893-47dd-8757-ee7df20765a5.xlsx&nfix=pdf&name=115.xlsx' > .tmp/ops18/115.pdf
date -u +%FT%TZ
sha256sum .tmp/ops18/115.csv .tmp/ops18/115.pdf
python3 -m venv .tmp/ops18/venv
.tmp/ops18/venv/bin/pip install 'pymupdf==2.1'
```

以下程式重新讀取官方 CSV、核對 PDF 日期格底色，並與交件逐日比較；重算總數及週末差異，不只檢查 JSON 格式。PDF 座標以本次雜湊版本為準，單位為 point，左上角為原點。若雜湊或版面改變，程式會停止，需人工重讀公告與圖例，不能直接把新版本套入舊座標。

```python
import csv
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
import pymupdf

root = Path('.tmp/ops18')
data = json.loads(Path('docs/calendars/gov-office-days-2026-11-14_2026-12-03.json').read_text())
for name, meta in [('115.csv', data['source']), ('115.pdf', data['crossCheck'])]:
    assert hashlib.sha256((root / name).read_bytes()).hexdigest() == meta['sha256'], name
rows = list(csv.DictReader((root / '115.csv').read_text(encoding='utf-8-sig').splitlines()))
pdf = pymupdf.open(root / '115.pdf')
assert len(pdf) == 1
page = pdf[0]
spans = [s for b in page.get_text('dict')['blocks']
         for line in b.get('lines', []) for s in line['spans']]
pink = [d['rect'] for d in page.get_drawings() if d['fill'] and
        all(abs(a-b) < .001 for a,b in zip(d['fill'], (1,.6,1)))]
assert pink, 'Missing PDF holiday fills'
assert len(data['days']) == 20
office_count = 0
for i, day in enumerate(data['days']):
    dt = date(2026, 11, 14) + timedelta(days=i)
    assert day['date'] == dt.isoformat()
    matches = [(n,r) for n,r in enumerate(rows, 2)
               if r['西元日期'] == dt.strftime('%Y%m%d')]
    assert len(matches) == 1
    line, row = matches[0]
    assert row['是否放假'] in ('0', '2') and row['備註'] == ''
    assert row['星期'] == '一二三四五六日'[dt.weekday()]
    office = row['是否放假'] == '0'
    xlo, xhi = (214,368) if dt.month == 11 else (368,522)
    cells = [s for s in spans if s['text'].strip() == str(dt.day) and
             xlo < s['bbox'][0] < xhi and 600 < s['bbox'][1] < 735]
    assert len(cells) == 1, dt
    box = pymupdf.Rect(cells[0]['bbox'])
    holiday = any((box.tl + box.br) / 2 in rect for rect in pink)
    assert office == (not holiday), dt
    assert day['weekday'] == '星期' + row['星期']
    assert day['isOfficeDay'] is office
    assert day['reason'] == (None if office else '週末')
    assert day['isMakeupWorkday'] is False
    assert day['differsFromWeekendRule'] is (office != (dt.weekday() < 5))
    assert not day['differsFromWeekendRule']
    assert day['sourceReference'] == dict(line=line, rawIsHoliday=row['是否放假'], rawNote='')
    assert day['crossCheckReference'] == dict(page=1, month=dt.month, day=dt.day,
                                            cellFill='white' if office else 'pink')
    office_count += office
    print(f"{dt} {day['weekday']} office={office} CSV:{line} PDF:1/{dt.month}/{dt.day} OK")
assert data['startDate'] == data['days'][0]['date'] == '2026-11-14'
assert data['endDate'] == data['days'][-1]['date'] == '2026-12-03'
assert data['summary'] == dict(totalDays=20, officeDays=office_count, nonOfficeDays=20-office_count,
    nationalHolidays=0, substituteHolidays=0, adjustedHolidays=0, makeupWorkdays=0,
    weekendRuleExceptions=[])
assert office_count == 14
assert data['crossCheck']['isConsistent'] is True
assert data['crossCheck']['comparedDays'] == 20 and data['crossCheck']['mismatches'] == []
print('PASS: 20 dates, 14 office days, 6 weekends; CSV/PDF agree, no weekend exceptions.')
```

以 `.tmp/ops18/venv/bin/python` 執行上段程式。若要更新交件，先重新核對兩份原件，依 CSV 重建 `days`，填入新的抓取完成時間、SHA256、列號與 PDF 引用，再執行相同核對及 `python3 -B scripts/check.py`。不以通過舊版測試代替新版核對。

## 未證明的範圍

不含地方臨時停班、天然災害停班或日後新增公告；不代表交易所、銀行、學校或民間公司行事曆。本案未連正式機、未執行 JC-62、未驗證 P4 的載入介面，也未替個別公司重新裁定寬限截止日。
