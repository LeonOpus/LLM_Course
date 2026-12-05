"""Three training database structures and independently authored held-out questions."""

from dataclasses import dataclass
import random


@dataclass(frozen=True)
class Example:
    id: str
    schema: str
    category: str
    question: str
    sql: str
    ordered: bool = False


TRAIN_DOMAINS = {
    "retail": ("stores", "buyers", "orders", "items", "门店", "买家", "订单", "明细"),
    "payments": ("branches", "members", "transfers", "transfer_fees", "支行", "会员", "转账", "费用明细"),
    "claims": ("offices", "policyholders", "claims", "claim_costs", "办事处", "投保人", "理赔单", "支出明细"),
}

DDL = {
    key: f"""CREATE TABLE {site}(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE {person}(id INTEGER PRIMARY KEY, name TEXT NOT NULL, location_id INTEGER REFERENCES {site}(id));
CREATE TABLE {txn}(id INTEGER PRIMARY KEY, person_id INTEGER REFERENCES {person}(id), opened_on TEXT NOT NULL, state TEXT NOT NULL, amount_cents INTEGER NOT NULL);
CREATE TABLE {detail}(id INTEGER PRIMARY KEY, record_id INTEGER REFERENCES {txn}(id), label TEXT NOT NULL, value_cents INTEGER NOT NULL);"""
    for key, (site, person, txn, detail, *_) in TRAIN_DOMAINS.items()
}
DDL["service"] = """CREATE TABLE service_centers(center_code TEXT PRIMARY KEY, label TEXT NOT NULL, region TEXT NOT NULL);
CREATE TABLE customer_tiers(tier_key TEXT PRIMARY KEY, title TEXT NOT NULL, level_num INTEGER NOT NULL);
CREATE TABLE support_requests(ticket_no INTEGER PRIMARY KEY, center TEXT REFERENCES service_centers(center_code), tier TEXT REFERENCES customer_tiers(tier_key), opened_at TEXT NOT NULL, closed_at TEXT, priority TEXT NOT NULL, promised_hours INTEGER NOT NULL, handling_cents INTEGER NOT NULL);
CREATE TABLE ticket_updates(update_id INTEGER PRIMARY KEY, ticket INTEGER REFERENCES support_requests(ticket_no), channel TEXT NOT NULL, logged_at TEXT NOT NULL);"""
DDL["billing"] = """CREATE TABLE billing_units(unit_key TEXT PRIMARY KEY, display_name TEXT NOT NULL);
CREATE TABLE invoices(invoice_no INTEGER PRIMARY KEY, unit TEXT REFERENCES billing_units(unit_key), issued_on TEXT NOT NULL, due_on TEXT NOT NULL, cleared_on TEXT, total_cents INTEGER NOT NULL);
CREATE TABLE receipts(receipt_no INTEGER PRIMARY KEY, invoice INTEGER REFERENCES invoices(invoice_no), paid_on TEXT NOT NULL, paid_cents INTEGER NOT NULL);"""

GLOSSARY = {
    key: f"{site} 是{s}，{person} 是{p}，{txn} 是{t}，{detail} 是{d}。opened_on 是 ISO 日期。state 取 open、closed、cancelled。amount_cents 和 value_cents 单位为分。"
    for key, (site, person, txn, detail, s, p, t, d) in TRAIN_DOMAINS.items()
}
GLOSSARY.update({
    "service": "opened_at、closed_at 和 logged_at 统一为 UTC 的 YYYY-MM-DD HH:MM:SS，closed_at 为 NULL 表示未结单。priority 取 high、normal。handling_cents 为办理成本，单位分。工单只有已结单且实际用时严格超过 promised_hours 才算逾期。",
    "billing": "issued_on、due_on、cleared_on、paid_on 是 ISO 日期。cleared_on 为 NULL 表示账单未结清。total_cents、paid_cents 单位为分。一次结清可能涉及多笔回款。",
})


def examples():
    train = []
    for key, (site, person, txn, detail, s, p, t, d) in TRAIN_DOMAINS.items():
        entries = []
        for state, label in (("open", "未关闭"), ("closed", "已关闭"), ("cancelled", "已取消")):
            entries += [
                ("filter", f"{label}的{t}有多少条？", f"SELECT COUNT(*) FROM {txn} WHERE state='{state}'", False),
                ("filter", f"给出金额至少 10000 分且{label}的{t}编号，由小到大。", f"SELECT id FROM {txn} WHERE state='{state}' AND amount_cents>=10000 ORDER BY id", True),
                ("aggregate", f"各{s}有多少{label}的{t}？只列有记录的{s}名称、记录数，按名称排序。", f"SELECT s.name,COUNT(*) FROM {site} s JOIN {person} p ON p.location_id=s.id JOIN {txn} t ON t.person_id=p.id WHERE t.state='{state}' GROUP BY s.id ORDER BY s.name", True),
                ("group", f"找出有至少 2 条{label}{t}的{p}，返回其编号和{t}数，按编号升序。", f"SELECT person_id,COUNT(*) FROM {txn} WHERE state='{state}' GROUP BY person_id HAVING COUNT(*)>=2 ORDER BY person_id", True),
                ("subquery", f"按编号升序列出从来没有{label}{t}的{p}编号。", f"SELECT p.id FROM {person} p WHERE NOT EXISTS (SELECT 1 FROM {txn} t WHERE t.person_id=p.id AND t.state='{state}') ORDER BY p.id", True),
                ("join", f"计算{label}{t}对应的全部{d}金额之和，只返回分。没有记录返回 0。", f"SELECT COALESCE(SUM(d.value_cents),0) FROM {detail} d JOIN {txn} t ON d.record_id=t.id WHERE t.state='{state}'", False),
            ]
        for month in (1, 2, 3, 4, 5):
            begin, end = f"2026-{month:02d}-01", f"2026-{month+1:02d}-01"
            entries += [
                ("date", f"统计 2026 年 {month} 月新开的{t}数量，不计后续月份。", f"SELECT COUNT(*) FROM {txn} WHERE opened_on>='{begin}' AND opened_on<'{end}'", False),
                ("date", f"求 2026 年 {month} 月打开的所有{t}金额合计，单位分，无记录时为 0。", f"SELECT COALESCE(SUM(amount_cents),0) FROM {txn} WHERE opened_on>='{begin}' AND opened_on<'{end}'", False),
                ("join", f"2026 年 {month} 月至少有一笔{t}的{p}叫什么？返回姓名并按编号升序。", f"SELECT p.name FROM {person} p WHERE EXISTS (SELECT 1 FROM {txn} t WHERE t.person_id=p.id AND t.opened_on>='{begin}' AND t.opened_on<'{end}') ORDER BY p.id", True),
            ]
        for n in (2, 3, 4, 5, 6):
            entries += [
                ("limit", f"列出金额最高的 {n} 笔{t}编号和金额，金额相同按编号升序。", f"SELECT id,amount_cents FROM {txn} ORDER BY amount_cents DESC,id LIMIT {n}", True),
                ("group", f"取{t}数最多的前 {n} 个{p}编号和笔数，同笔数按编号升序。", f"SELECT person_id,COUNT(*) AS n FROM {txn} GROUP BY person_id ORDER BY n DESC,person_id LIMIT {n}", True),
                ("window", f"每个{p}最多取最近 {n} 笔{t}。同日优先大编号，返回{p}编号、{t}编号，按{p}和排名升序。", f"WITH ranked AS (SELECT id,person_id,ROW_NUMBER() OVER(PARTITION BY person_id ORDER BY opened_on DESC,id DESC) AS r FROM {txn}) SELECT person_id,id FROM ranked WHERE r<={n} ORDER BY person_id,r", True),
            ]
        train.extend(Example(f"{key}-{i:02}", key, *entry) for i, entry in enumerate(entries, 1))

    dev = [
        ("filter", "返回所有未结清账单的账单号，按编号升序。", "SELECT invoice_no FROM invoices WHERE cleared_on IS NULL ORDER BY invoice_no", True),
        ("filter", "查询账单总额大于 20000 分的账单数量。", "SELECT COUNT(*) FROM invoices WHERE total_cents>20000", False),
        ("date", "2026 年 2 月开出了多少账单？", "SELECT COUNT(*) FROM invoices WHERE issued_on>='2026-02-01' AND issued_on<'2026-03-01'", False),
        ("group", "按单位名升序列出每个单位名称和账单数，含没开账单的单位。", "SELECT u.display_name,COUNT(i.invoice_no) FROM billing_units u LEFT JOIN invoices i ON i.unit=u.unit_key GROUP BY u.unit_key ORDER BY u.display_name", True),
        ("group", "各个有回款的账单分别收到多少分？返回账单编号和合计分，按编号升序。", "SELECT invoice,SUM(paid_cents) FROM receipts GROUP BY invoice ORDER BY invoice", True),
        ("join", "分别汇总各单位收到的回款，给出单位代码、回款分，含零回款，按代码排序。", "SELECT u.unit_key,COALESCE(SUM(r.paid_cents),0) FROM billing_units u LEFT JOIN invoices i ON i.unit=u.unit_key LEFT JOIN receipts r ON r.invoice=i.invoice_no GROUP BY u.unit_key ORDER BY u.unit_key", True),
        ("subquery", "哪些账单从未回款？只要账单号，按编号升序。", "SELECT i.invoice_no FROM invoices i WHERE NOT EXISTS (SELECT 1 FROM receipts r WHERE r.invoice=i.invoice_no) ORDER BY i.invoice_no", True),
        ("date", "迟于到期日才结清的账单有几张？", "SELECT COUNT(*) FROM invoices WHERE cleared_on>due_on", False),
        ("limit", "回款最高的前 3 笔，返回回款编号和金额。金额相同编号小的先显示。", "SELECT receipt_no,paid_cents FROM receipts ORDER BY paid_cents DESC,receipt_no LIMIT 3", True),
        ("window", "每个有账单的单位找最近一张账单，按开票日及账单编号从大到小判断最近。返回单位代码和账单编号，按单位代码升序。", "WITH x AS (SELECT unit,invoice_no,ROW_NUMBER() OVER(PARTITION BY unit ORDER BY issued_on DESC,invoice_no DESC) n FROM invoices) SELECT unit,invoice_no FROM x WHERE n=1 ORDER BY unit", True),
    ]
    test = [
        ("filter", "目前还有几个工单未结单？", "SELECT COUNT(*) FROM support_requests WHERE closed_at IS NULL", False),
        ("filter", "列出办理成本至少 5000 分的高优先级工单编号，按编号升序。", "SELECT ticket_no FROM support_requests WHERE handling_cents>=5000 AND priority='high' ORDER BY ticket_no", True),
        ("filter", "统计已关闭的普通优先级工单数量。", "SELECT COUNT(*) FROM support_requests WHERE closed_at IS NOT NULL AND priority='normal'", False),
        ("date", "2026 年 2 月新建的工单有几张？", "SELECT COUNT(*) FROM support_requests WHERE opened_at>='2026-02-01' AND opened_at<'2026-03-01'", False),
        ("date", "计算 2026 年 2 月新增工单的成本合计，单位分，没有记录取 0。", "SELECT COALESCE(SUM(handling_cents),0) FROM support_requests WHERE opened_at>='2026-02-01' AND opened_at<'2026-03-01'", False),
        ("date", "只返回 2026 年 3 月 1 日当天更新的数量。", "SELECT COUNT(*) FROM ticket_updates WHERE logged_at>='2026-03-01' AND logged_at<'2026-03-02'", False),
        ("group", "统计各个有工单的中心受理数量，给出中心代码、工单数，按代码升序。", "SELECT center,COUNT(*) FROM support_requests GROUP BY center ORDER BY center", True),
        ("group", "哪些中心至少受理了 4 张工单？返回中心代码和数量，按代码升序。", "SELECT center,COUNT(*) FROM support_requests GROUP BY center HAVING COUNT(*)>=4 ORDER BY center", True),
        ("group", "按优先级统计未结单数量，只列有未结单的优先级，返回优先级和数量，按优先级升序。", "SELECT priority,COUNT(*) FROM support_requests WHERE closed_at IS NULL GROUP BY priority ORDER BY priority", True),
        ("join", "列出每个服务中心的名称和受理工单数，没工单的要显示 0，按中心名称升序。", "SELECT c.label,COUNT(s.ticket_no) FROM service_centers c LEFT JOIN support_requests s ON s.center=c.center_code GROUP BY c.center_code ORDER BY c.label", True),
        ("join", "列出每个有工单的客户等级名称和办理成本总额（分），按等级名称升序。", "SELECT c.title,SUM(s.handling_cents) FROM customer_tiers c JOIN support_requests s ON s.tier=c.tier_key GROUP BY c.tier_key ORDER BY c.title", True),
        ("join", "按区域统计工单数量，没工单的区域也算 0。返回区域和数量，按区域升序。", "SELECT c.region,COUNT(s.ticket_no) FROM service_centers c LEFT JOIN support_requests s ON s.center=c.center_code GROUP BY c.region ORDER BY c.region", True),
        ("join", "找出有电话更新的工单数量，重复更新的工单只计一次。电话渠道值为 phone。", "SELECT COUNT(DISTINCT ticket) FROM ticket_updates WHERE channel='phone'", False),
        ("join", "按中心代码返回所有中心的工单更新次数，没更新的计 0。返回中心代码、次数，按代码升序。", "SELECT c.center_code,COUNT(u.update_id) FROM service_centers c LEFT JOIN support_requests s ON s.center=c.center_code LEFT JOIN ticket_updates u ON u.ticket=s.ticket_no GROUP BY c.center_code ORDER BY c.center_code", True),
        ("subquery", "按编号升序列出从没记录过更新的工单号。", "SELECT s.ticket_no FROM support_requests s WHERE NOT EXISTS(SELECT 1 FROM ticket_updates u WHERE u.ticket=s.ticket_no) ORDER BY s.ticket_no", True),
        ("subquery", "列出从未办理过高优先级工单的中心代码，按代码升序。", "SELECT c.center_code FROM service_centers c WHERE NOT EXISTS(SELECT 1 FROM support_requests s WHERE s.center=c.center_code AND s.priority='high') ORDER BY c.center_code", True),
        ("subquery", "有线上更新且还没结单的工单一共有多少张？线上渠道值为 web，每个工单只计一次。", "SELECT COUNT(*) FROM support_requests s WHERE s.closed_at IS NULL AND EXISTS(SELECT 1 FROM ticket_updates u WHERE u.ticket=s.ticket_no AND u.channel='web')", False),
        ("limit", "办理成本最高的 3 张工单，输出工单号和成本分，成本相同编号小的排前面。", "SELECT ticket_no,handling_cents FROM support_requests ORDER BY handling_cents DESC,ticket_no LIMIT 3", True),
        ("limit", "列出最后打开的 4 张工单，只要编号，时间相同取编号更大的在前面。", "SELECT ticket_no FROM support_requests ORDER BY opened_at DESC,ticket_no DESC LIMIT 4", True),
        ("window", "每个有工单的中心取最近打开的一件。时间相同取编号大的。返回中心代码和工单号，按中心代码升序。", "WITH x AS (SELECT center,ticket_no,ROW_NUMBER() OVER(PARTITION BY center ORDER BY opened_at DESC,ticket_no DESC) rn FROM support_requests) SELECT center,ticket_no FROM x WHERE rn=1 ORDER BY center", True),
        ("window", "每个有工单的客户等级按成本选出最多两张工单，同成本优先小编号。输出等级代码、工单号，按等级和排名升序。", "WITH x AS (SELECT tier,ticket_no,ROW_NUMBER() OVER(PARTITION BY tier ORDER BY handling_cents DESC,ticket_no) rn FROM support_requests) SELECT tier,ticket_no FROM x WHERE rn<=2 ORDER BY tier,rn", True),
        ("sla", "已结单的工单中，逾期工单有多少张？", "SELECT COUNT(*) FROM support_requests WHERE closed_at IS NOT NULL AND unixepoch(closed_at)-unixepoch(opened_at)>promised_hours*3600", False),
        ("sla", "列出每个有逾期工单的中心代码及逾期工单数量，按中心代码升序。", "SELECT center,COUNT(*) FROM support_requests WHERE closed_at IS NOT NULL AND unixepoch(closed_at)-unixepoch(opened_at)>promised_hours*3600 GROUP BY center ORDER BY center", True),
        ("sla", "所有已结单工单中，恰好耗完承诺时限才结单的有几张？", "SELECT COUNT(*) FROM support_requests WHERE closed_at IS NOT NULL AND unixepoch(closed_at)-unixepoch(opened_at)=promised_hours*3600", False),
    ]
    return {
        "train": train,
        "dev": [Example(f"D{i:02}", "billing", *entry) for i, entry in enumerate(dev, 1)],
        "test": [Example(f"T{i:02}", "service", *entry) for i, entry in enumerate(test, 1)],
    }


def populate(db, schema, seed):
    from datetime import datetime, timedelta
    rng = random.Random(seed)
    db.executescript(DDL[schema])
    if schema in TRAIN_DOMAINS:
        site, person, txn, detail, *_ = TRAIN_DOMAINS[schema]
        db.executemany(f"INSERT INTO {site} VALUES(?,?)", [(i, f"网点{i}") for i in range(1, 8)])
        db.executemany(f"INSERT INTO {person} VALUES(?,?,?)", [(i, f"用户{i}", rng.randrange(1, 7)) for i in range(1, 15)])
        db.executemany(f"INSERT INTO {txn} VALUES(?,?,?,?,?)", [
            (i, rng.randrange(1, 12), f"2026-{1+i%5:02}-{rng.randrange(1,28):02}",
             rng.choice(("open", "closed", "cancelled")), rng.randrange(10, 80)*500)
            for i in range(1, 76)])
        db.executemany(f"INSERT INTO {detail} VALUES(?,?,?,?)", [
            (i, rng.randrange(1, 76), ("服务", "赠品", "维修")[i%3], rng.randrange(1, 60)*100)
            for i in range(1, 96)])
    if schema == "billing":
        units = [(f"U{i}", f"核算中心{i}") for i in range(6)]
        db.executemany("INSERT INTO billing_units VALUES(?,?)", units)
        invoices = []
        for i in range(1, 38):
            start = datetime(2026, 1, 1) + timedelta(days=rng.randrange(80))
            due = start + timedelta(days=14)
            paid = None if i % 4 == 0 else (due + timedelta(days=rng.randrange(-4, 9))).date().isoformat()
            invoices.append((i, rng.choice(units[:5])[0], start.date().isoformat(), due.date().isoformat(), paid, rng.randrange(1, 50)*1000))
        db.executemany("INSERT INTO invoices VALUES(?,?,?,?,?,?)", invoices)
        db.executemany("INSERT INTO receipts VALUES(?,?,?,?)", [
            (i, rng.randrange(1, 34), f"2026-03-{i%27+1:02}", rng.randrange(1, 20)*500)
            for i in range(1, 45)])
    if schema == "service":
        centers = [("NW", "北方一部", "北"), ("NE", "北方二部", "北"), ("SE", "南方一部", "南"),
                   ("SW", "南方二部", "南"), ("WC", "西部热线", "西"), ("EC", "东部备援", "东")]
        db.executemany("INSERT INTO service_centers VALUES(?,?,?)", centers)
        db.executemany("INSERT INTO customer_tiers VALUES(?,?,?)", [("A","重要客户",3),("B","标准客户",2),("C","试用客户",1)])
        tickets = []
        origin = datetime(2026, 1, 25, 8)
        for i in range(1, 61):
            center = rng.choice(centers[:5])[0]
            opened = origin + timedelta(hours=rng.randrange(0, 1250)//8*8)
            promised = rng.choice((8, 16, 24, 48))
            factor = rng.choice((-5, -2, 0, 1, 10, 24))
            closed = None if rng.randrange(5) == 0 else opened + timedelta(hours=promised+factor)
            priority = "normal" if center == "WC" else rng.choice(("high","normal"))
            tickets.append((i, center, rng.choice(("A","B","C")), str(opened), str(closed) if closed else None,
                            priority, promised, rng.randrange(0, 56)*200))
        db.executemany("INSERT INTO support_requests VALUES(?,?,?,?,?,?,?,?)", tickets)
        updates = []
        for i in range(1, 88):
            target = rng.choice(tickets[:55])
            time = datetime.fromisoformat(target[3]) + timedelta(hours=rng.randrange(1, 6))
            updates.append((i, target[0], rng.choice(("phone","web","desk")), str(time)))
        # Cover the date boundary in both fixtures.
        updates.extend(((88, 1, "desk", "2026-03-01 00:00:00"), (89, 1, "phone", "2026-03-02 00:00:00")))
        db.executemany("INSERT INTO ticket_updates VALUES(?,?,?,?)", updates)
    db.commit()
