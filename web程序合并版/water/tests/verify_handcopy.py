# -*- coding: utf-8 -*-
"""制作手抄单取数口径回归（2026-11-17 逻辑重写）。

背景：原实现以「上一月的抄表记录」为手抄单清单来源，且把「抄表员」当作行过滤
条件 —— 弹窗里填一个系统里没人用过的名字，清单直接 0 行、导出返回 400。
本次重写为：
  1. 清单 = **在册租户**（tenants.deactivated=0），每个租户名称提取两次
     （水表一条、电表一条）；
  2. 「上期读数」逐月向前回溯：从上一月的抄表记录开始，按（租户名称, 类型）
     匹配；上一月没有就继续向前逐月找，直到匹配到有值的月份；
  3. 「抄表员」**仅作页眉标注**，不参与取数与行过滤。

覆盖：
  [A] 取数口径：每租户恰好 2 条（水/电各一），且不含停用租户
  [B] 上期读数回溯：命中上一月 / 跨多月回溯 / 无历史留空
  [C] 抄表员不参与过滤：填「查无此人」清单行数不变、页眉照常标注
  [D] 导出链路：填「查无此人」导出 200（不是 400），表头与行数正确
  [E] 筛选口径：tenant_id / keyword 仍生效

隔离方案：全程用线上库副本（`wd.DB_PATH` 指向 temp 副本），不写线上库；
结束前回读线上库字节数核对未变。
"""
import os
import sys
import json
import re
import shutil
import sqlite3
import tempfile

WATER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.dirname(WATER)
sys.path.insert(0, WATER)
# 自动化测试禁止自动拉起 Excel（否则每次导出都开一个 Excel 实例：进程堆积
# + 生成 ~$ 锁文件 + 文件被占用删不掉）。见 blueprints 里 startfile 的开关。
os.environ.setdefault("WATER_NO_AUTO_OPEN", "1")

os.chdir(WATER)

from core import web_data as wd  # noqa: E402

LIVE = wd.DB_PATH
_before_size = os.path.getsize(LIVE) if os.path.isfile(LIVE) else 0

WORK = tempfile.mkdtemp(prefix="handcopy_")
COPY = os.path.join(WORK, "copy.db")
BAKDIR = os.path.join(WORK, "backups")
os.makedirs(BAKDIR, exist_ok=True)

# 线上库 → 副本（只读）
_src = None
for _u in ("file:" + LIVE.replace("\\", "/") + "?mode=ro",
           "file:" + LIVE.replace("\\", "/") + "?immutable=1"):
    try:
        _c = sqlite3.connect(_u, uri=True)
        _c.execute("SELECT count(*) FROM sqlite_master").fetchone()
        _src = _c
        break
    except sqlite3.OperationalError:
        pass
if _src is None:
    raise SystemExit("无法只读打开线上库: " + LIVE)
_src.backup(sqlite3.connect(COPY))
_src.close()
wd.DB_PATH = COPY

PASS = FAIL = 0
FAILURES = []


def ck(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK] %s" % name)
    else:
        FAIL += 1
        FAILURES.append(name)
        print("  [!!] %s  %s" % (name, detail))


def _tenants():
    return wd.fetch_all("SELECT id, name, deactivated FROM tenants ORDER BY id")


print("=" * 70)
print("制作手抄单取数口径回归（清单=在册租户 / 上期读数逐月回溯 / 抄表员仅标注）")
print("=" * 70)

# ---------------------------------------------------------------- [A] 取数口径
print("\n[A] 取数口径：每个在册租户生成 2 条")
active = [t for t in _tenants() if (t["deactivated"] or 0) == 0]
inactive = [t for t in _tenants() if (t["deactivated"] or 0) != 0]
rows = wd.build_handcopy_rows("2026-10")
ck("A1 取数有结果", len(rows) > 0, str(len(rows)))
ck("A2 行数 = 在册租户数 × 2", len(rows) == len(active) * 2,
   "实际 %d，在册租户 %d" % (len(rows), len(active)))

by_tenant = {}
for r in rows:
    by_tenant.setdefault(r["tenant_name"], []).append(r)
ck("A3 每个在册租户恰好 2 条", all(len(v) == 2 for v in by_tenant.values()),
   str({k: len(v) for k, v in by_tenant.items() if len(v) != 2}))
ck("A4 每条都是「水」「电」各一",
   all(sorted(x["meter_type"] for x in v) == ["水", "电"] for v in by_tenant.values()))
ck("A5 清单只含在册租户",
   set(by_tenant) == {t["name"] for t in active},
   "多出: %s" % (set(by_tenant) - {t["name"] for t in active}))
if inactive:
    ck("A6 停用租户不出现在清单里",
       not (set(by_tenant) & {t["name"] for t in inactive}))
else:
    print("  [--] A6 无停用租户数据，跳过")

# ---------------------------------------------------------------- [B] 回溯
print("\n[B] 上期读数逐月向前回溯")
hist = wd.list_reading_history_for_handcopy("2026-10")
ck("B1 回溯历史非空", len(hist) > 0, str(len(hist)))
# 与历史表直接对照：每个 (租户,类型) 应等于「本期之前最近一条非空 current_reading」
raw = wd.fetch_all("""SELECT t.name AS tn, m.meter_type AS mt, mr.current_reading AS cr,
                             mr.reading_date AS rd
                      FROM meter_readings mr JOIN meters m ON mr.meter_id = m.id
                      LEFT JOIN tenants t ON m.tenant_id = t.id
                      WHERE mr.reading_date < '2026-10-01' AND mr.current_reading IS NOT NULL
                      ORDER BY mr.reading_date DESC, mr.id DESC""")
expect = {}
for r in raw:
    k = ((r["tn"] or "").strip(), (r["mt"] or "").strip())
    if k not in expect:
        expect[k] = r["cr"]
mismatch = [(k, hist.get(k, {}).get("current_reading"), v)
            for k, v in expect.items()
            if abs((hist.get(k, {}).get("current_reading") or 0) - (v or 0)) > 1e-9]
ck("B2 回溯结果 == 最近一条非空读数（逐月回溯的等价实现）", not mismatch,
   str(mismatch[:3]))
back = [r for r in rows if r["previous_reading"] is not None
        and r["reading_date"][:7] != "2026-09"]
print("  [--] 需要跨月回溯的项：%d 条" % len(back))
for r in back[:3]:
    print("         %s %s → 来源 %s" % (r["tenant_name"], r["meter_type"], r["reading_date"][:7]))
ck("B3 无历史的行上期读数为空（不编造）",
   all(r["previous_reading"] is None for r in rows if r["reading_date"] == ""))

# ---------------------------------------------------------------- [C] 抄表员不参与过滤
print("\n[C] 抄表员仅作页眉标注，不参与过滤")
NO_SUCH = "查无此人_测试专用"
r_none = wd.build_handcopy_rows("2026-10")
r_some = wd.build_handcopy_rows("2026-10")          # 同一份数据，抄表员在别处处理
ck("C1 取数层与抄表员无关（签名不含 reader）",
   "reader" not in wd.build_handcopy_rows.__code__.co_varnames,
   str(wd.build_handcopy_rows.__code__.co_varnames))

import app as water_app  # noqa: E402

with water_app.app.test_client() as c:
    c.post("/login", data={"username": "admin", "password": "admin"})

    def page_items(reader):
        r = c.get("/readings/handcopy?month=2026-10&reader=" + reader)
        import re, json
        m = re.search(r"const ITEMS = (\[.*?\]);", r.get_data(as_text=True), re.S)
        return r.status_code, (json.loads(m.group(1)) if m else None)

    st_a, items_a = page_items("")
    st_b, items_b = page_items(NO_SUCH)
    ck("C2 两种抄表员下清单行数一致", len(items_a or []) == len(items_b or []),
       "%s vs %s" % (len(items_a or []), len(items_b or [])))
    # 产出行数 = 有历史读数的行数（「回溯无历史」的留空行已在产出前剔除，见 F 组）
    expect_rows = len([r for r in rows if r["previous_reading"] is not None])
    ck("C3 填「查无此人」清单仍有全部数据行", len(items_b or []) == expect_rows,
       "%s vs %s" % (len(items_b or []), expect_rows))
    ck("C4 页面不因抄表员而报空", st_b == 200 and items_b, str(st_b))

    # ---------------------------------------------------------------- [D] 导出链路
    print("\n[D] 导出链路：填「查无此人」不得 400")
    resp = c.get("/api/readings/handcopy/export?month=2026-10&reader=%s&group=order" % NO_SUCH)
    ck("D1 导出返回 200（不是 400）", resp.status_code == 200, str(resp.status_code))
    if resp.status_code == 200:
        from openpyxl import load_workbook
        import io
        ws = load_workbook(io.BytesIO(resp.get_data())).active
        headers = [ws.cell(4, ci).value for ci in range(1, 9)]
        ck("D2 表头正确（含「表号」）",
           headers == ["序号", "表号", "户主", "类型", "上期读数", "本期读数", "用量", "备注"],
           str(headers))
        # 数据行 = 产出清单行数 + 分页时每页重复的表头/页脚
        n_data = sum(1 for rr in range(5, ws.max_row + 1)
                     if isinstance(ws.cell(rr, 3).value, str)
                     and ws.cell(rr, 3).value.strip()
                     and ws.cell(rr, 3).value.strip() not in ("户主",))
        ck("D3 导出数据行数与产出清单一致", n_data == len(items_b),
           "%d vs %d" % (n_data, len(items_b)))
        meta2 = str(ws.cell(2, 1).value or "")
        ck("D4 页眉标注了填写的抄表员", NO_SUCH in meta2, meta2[:80])

    # ---------------------------------------------------------------- [E] 筛选口径
    print("\n[E] 筛选口径仍生效")
    one = wd.build_handcopy_rows("2026-10", tenant_id=active[0]["id"])
    ck("E1 tenant_id 筛选生效", len(one) == 2 and
       all(r["tenant_name"] == active[0]["name"] for r in one), str(len(one)))
    kw = active[0]["name"][:2]
    bykw = wd.build_handcopy_rows("2026-10", keyword=kw)
    ck("E2 keyword 筛选生效（租户名）", len(bykw) > 0 and len(bykw) < len(rows),
       "%d vs %d" % (len(bykw), len(rows)))

    # ------------------------------------------------------- [F] 产出过滤 + 序号连续
    print("\n[F] 产出过滤：剔除「回溯无历史」的留空行，序号保持连续")
    with_history = [r for r in rows if r["previous_reading"] is not None]
    ck("F1 产出行数 == 有历史读数的行数", len(items_b) == len(with_history),
       "%d vs %d" % (len(items_b), len(with_history)))
    ck("F2 产出清单里没有「上期读数为空」的行",
       all(it["previous_reading"] is not None for it in items_b))
    zero_rows = [r for r in rows if r["previous_reading"] == 0]
    if zero_rows:
        kept = sum(1 for it in items_b if it["previous_reading"] == 0)
        ck("F3 上期读数 = 0 的行被保留（0 是有效值，不能当空值误删）",
           kept == len(zero_rows), "%d vs %d" % (kept, len(zero_rows)))
    else:
        print("  [--] F3 无上期读数=0 的数据，跳过")

    # 打印页序号：直接断言**后端统一编号** it.seq —— 打印页与 Excel 共用这一份，
    # 序号有单一来源可验证（不再靠「重放前端累加逻辑」自证）。
    seqs = [it.get("seq") for it in items_b]
    ck("F4 打印页序号连续（后端 seq = 1..N）",
       seqs == list(range(1, len(items_b) + 1)),
       "实际前 8 个: %s" % seqs[:8])
    ck("F4b 产出清单的 seq 字段齐全", all(s is not None for s in seqs))

    # 「共 N 户」= 过滤后唯一租户数
    hh = {(it["tenant_name"] or "").strip() for it in items_b}
    hh.discard("")
    meta_b = json.loads(re.search(r"const META = (\{.*?\});",
                                  c.get("/readings/handcopy?month=2026-10&reader=" + NO_SUCH)
                                   .get_data(as_text=True), re.S).group(1))
    ck("F4c 「共 N 户」按过滤后重算", meta_b.get("total") == len(hh),
       "%s vs %s" % (meta_b.get("total"), len(hh)))

    from openpyxl import load_workbook
    import io
    for g in ("order", "address"):
        resp_g = c.get("/api/readings/handcopy/export?month=2026-10&group=%s" % g)
        ck("F5 导出(%s) 返回 200" % g, resp_g.status_code == 200, str(resp_g.status_code))
        if resp_g.status_code != 200:
            continue
        ws_g = load_workbook(io.BytesIO(resp_g.get_data())).active
        nums = [ws_g.cell(rr, 1).value for rr in range(1, ws_g.max_row + 1)
                if isinstance(ws_g.cell(rr, 1).value, int)]
        ck("F6 导出(%s) 序号连续不间断" % g,
           nums == list(range(1, len(nums) + 1)),
           "实际 %s" % nums[:8])
        ck("F6b 导出(%s) 序号 == 后端统一编号（与打印页同源）" % g,
           nums == seqs, "导出 %s vs 后端 %s" % (nums[:6], seqs[:6]))
        ck("F7 导出(%s) 数据行数 == 产出清单行数" % g, len(nums) == len(items_b),
           "%d vs %d" % (len(nums), len(items_b)))
        empties = sum(1 for rr in range(1, ws_g.max_row + 1)
                      if isinstance(ws_g.cell(rr, 1).value, int)
                      and ws_g.cell(rr, 5).value in (None, ""))
        ck("F8 导出(%s) 上期读数列无空" % g, empties == 0, str(empties))

    # ------------------------------- [G] 整户无历史 → 该户整体退出清单且不计户数
    # 目的：让「共 N 户」口径具备**区分力** —— 当前真实数据下每个租户至少有一行
    # 有历史，两种实现算出的户数恰好相同（等价变异，断言无法区分）。
    # 这里在**副本库**上构造「某租户全部历史读数置空」，制造真实差异。
    print("\n[G] 整户无历史：该户行全部剔除，且不计入「共 N 户」")
    victim = active[0]
    # current_reading 有 NOT NULL 约束，不能置空 → 直接删掉该租户的历史记录
    # （操作对象是 temp 副本，结束时随 WORK 目录删除，绝不碰线上库）
    wd.execute("DELETE FROM meter_readings "
               "WHERE meter_id IN (SELECT id FROM meters WHERE tenant_id = ?)",
               (victim["id"],))
    try:
        rows2 = wd.build_handcopy_rows("2026-10")
        items2 = json.loads(re.search(r"const ITEMS = (\[.*?\]);",
                                      c.get("/readings/handcopy?month=2026-10")
                                       .get_data(as_text=True), re.S).group(1))
        meta2 = json.loads(re.search(r"const META = (\{.*?\});",
                                     c.get("/readings/handcopy?month=2026-10")
                                      .get_data(as_text=True), re.S).group(1))
        ck("G1 该租户的行已全部被剔除",
           all(it["tenant_name"] != victim["name"] for it in items2),
           "仍有 %s" % victim["name"])
        ck("G2 该租户不出现在取数层的「有历史」集合",
           all(r["tenant_name"] != victim["name"] for r in rows2
               if r["previous_reading"] is not None))
        hh2 = {(it["tenant_name"] or "").strip() for it in items2}
        hh2.discard("")
        ck("G3 「共 N 户」按剔除后重算（该户不计入）", meta2.get("total") == len(hh2),
           "%s vs %s" % (meta2.get("total"), len(hh2)))
        ck("G4 剔除后序号仍连续",
           [it.get("seq") for it in items2] == list(range(1, len(items2) + 1)),
           "N=%d" % len(items2))
    finally:
        # 无需还原：全程操作的是 temp 副本，结束时随 WORK 目录一起删除
        pass

    # ------------------------------- [H] 前端序号取自后端（静态结构断言）
    print("\n[H] 前端打印页使用后端统一编号 it.seq（静态断言）")
    tpl_path = os.path.join(WATER, "templates", "readings_handcopy.html")
    tpl = open(tpl_path, encoding="utf-8").read()
    ck("H1 模板行号单元格取自 it.seq", "${it.seq}" in tpl)
    ck("H2 模板不再自行累加序号（无任何 ++xxxSeq 写法）",
       not re.search(r"\+\+\s*\w*\s*seq", tpl, re.I),
       "匹配到: %s" % re.findall(r"\+\+\s*\w*\s*seq", tpl, re.I))
    ck("H3 模板 rowHtml 不再接收独立 seq 参数",
       "function rowHtml(it)" in tpl)
    ck("H4 前端按后端 group_title 切块（不再自行按地址聚合）",
       "it.group_title" in tpl and "map.set(key, [])" not in tpl)
    ck("H5 切换分组会重新向后端取数（分组顺序由后端给出）",
       "reloadForGroup" in tpl)

    # 静态断言：Excel 端也必须取后端统一编号。
    # 说明：Excel 端若改成「自行累加」，在当前数据下结果与后端 seq **完全相同**
    #（等价变异，运行时断言无法区分）；但一旦将来在明细行之间插入「组小计行」
    # 并同样走自增，序号就会错位。故此处用静态断言守住「必须用 it.get("seq")」。
    bp = os.path.join(WATER, "blueprints", "readings.py")
    bsrc = open(bp, encoding="utf-8").read()
    ck("H6 Excel 端取后端统一编号 it.get(\"seq\")，不自行累加",
       'seq = it.get("seq")' in bsrc)

    # ------------------- [I] 分组重排时序号仍连续（address 分组的真实风险场景）
    # 「按楼栋/地址分组」会把同一地址的租户并到一处 → **行序被重排**。
    # 序号若按租户原始序编号，就会出现 1,2,5,6,3,4… 的跳号 —— 这里构造该场景验证。
    print("\n[I] 分组重排时序号仍严格连续")
    t_rows = wd.fetch_all("SELECT id, name FROM tenants ORDER BY id")
    # ⚠️ 必须挑**当前产出清单里实际存在**的租户 —— G 组已把某个租户的历史删光，
    #    它的行已被过滤掉（改地址不影响行序，断言会失去区分力）。
    #    注意基准要**重新取**：items_b 是 G 组之前取的，会把已被剔除的租户算进来。
    cur_items = json.loads(re.search(r"const ITEMS = (\[.*?\]);",
                                     c.get("/readings/handcopy?month=2026-10")
                                      .get_data(as_text=True), re.S).group(1))
    live_names = {it["tenant_name"] for it in cur_items}
    cand = [r for r in t_rows if r["name"] in live_names]
    if len(cand) >= 3:
        ta, tb, tc = cand[0], cand[1], cand[2]
        wd.execute("UPDATE tenants SET address='AAA_组1' WHERE id=?", (ta["id"],))
        wd.execute("UPDATE tenants SET address='BBB_组2' WHERE id=?", (tb["id"],))
        wd.execute("UPDATE tenants SET address='AAA_组1' WHERE id=?", (tc["id"],))
        for g in ("order", "address"):
            resp_i = c.get("/api/readings/handcopy/export?month=2026-10&group=%s" % g)
            ck("I1 导出(%s) 仍返回 200" % g, resp_i.status_code == 200,
               str(resp_i.status_code))
            if resp_i.status_code != 200:
                continue
            ws_i = load_workbook(io.BytesIO(resp_i.get_data())).active
            nums_i = [ws_i.cell(rr, 1).value for rr in range(1, ws_i.max_row + 1)
                      if isinstance(ws_i.cell(rr, 1).value, int)]
            ck("I2 导出(%s) 序号恰为 1..N（分组重排也不跳号）" % g,
               nums_i == list(range(1, len(nums_i) + 1)),
               "前 8 个: %s" % nums_i[:8])
            html_i = c.get("/readings/handcopy?month=2026-10&group=%s" % g).get_data(as_text=True)
            items_i = json.loads(re.search(r"const ITEMS = (\[.*?\]);",
                                          html_i, re.S).group(1))
            seqs_i = [it.get("seq") for it in items_i]
            ck("I3 打印页(%s) seq 恰为 1..N" % g,
               seqs_i == list(range(1, len(seqs_i) + 1)),
               "前 8 个: %s" % seqs_i[:8])
            ck("I4 打印页(%s) 与导出(%s) 序号完全一致" % (g, g),
               seqs_i == nums_i, "打印 %s vs 导出 %s" % (seqs_i[:6], nums_i[:6]))
        # 该场景下地址分组确实会重排行序（否则本组断言无区分力）
        html_ord = c.get("/readings/handcopy?month=2026-10&group=order").get_data(as_text=True)
        html_addr = c.get("/readings/handcopy?month=2026-10&group=address").get_data(as_text=True)
        o = json.loads(re.search(r"const ITEMS = (\[.*?\]);", html_ord, re.S).group(1))
        ad = json.loads(re.search(r"const ITEMS = (\[.*?\]);", html_addr, re.S).group(1))
        ck("I5 该场景确实导致两种分组下行序不同（断言具备区分力）",
           [x["tenant_name"] for x in o] != [x["tenant_name"] for x in ad])
    else:
        print("  [--] I 租户数不足 3 个，跳过")

    # --------------------------- [J] 统一排序：类型拼音 → 表号；两端行序一致
    print("\n[J] 统一排序：[类型] 拼音升序 → [表号] 升序，两端行序一致")
    from blueprints.readings import (sort_table_rows, _row_sort_key, _type_sort_key)

    def _groups_of(items):
        """按 items 自带的 group_title 切块（与前端 groupItems 同语义）。"""
        out = []
        cur = None
        for it in items:
            t = it.get("group_title") or ""
            if cur is None or cur["group_title"] != t:
                cur = {"group_title": t, "rows": []}
                out.append(cur)
            cur["rows"].append(it)
        return out

    # 排序规则本身（纯函数，不依赖库）
    demo = [
        {"meter_type": "水", "meter_no": "S_02#", "tenant_name": "B"},
        {"meter_type": "电", "meter_no": "D_10#", "tenant_name": "C"},
        {"meter_type": "水", "meter_no": "S_01#", "tenant_name": "A"},
        {"meter_type": "电", "meter_no": "D_02#", "tenant_name": "D"},
    ]
    got = [(r["meter_type"], r["meter_no"]) for r in sort_table_rows(demo)]
    ck("J1 类型按拼音升序（电 diàn < 水 shuǐ → 电在前）",
       got == [("电", "D_02#"), ("电", "D_10#"), ("水", "S_01#"), ("水", "S_02#")],
       str(got))
    ck("J2 同类型内按表号升序",
       [r["meter_no"] for r in sort_table_rows(demo) if r["meter_type"] == "电"]
       == ["D_02#", "D_10#"])
    # 稳定性：键完全相同 → 保持原序
    same = [{"meter_type": "水", "meter_no": "S_01#", "tenant_name": "t%d" % i}
            for i in range(5)]
    ck("J3 排序稳定（键相同的行保持原序）",
       [r["tenant_name"] for r in sort_table_rows(same)]
       == [r["tenant_name"] for r in same])
    # 兜底：类型缺失 → 最后；未知类型 → 已知之后；表号缺失 → 该类最后
    fb = [
        {"meter_type": "水", "meter_no": "S_01#", "tenant_name": "A"},
        {"meter_type": None, "meter_no": "X_01#", "tenant_name": "B"},
        {"meter_type": "煤", "meter_no": "X_02#", "tenant_name": "C"},
        {"meter_type": "电", "meter_no": None, "tenant_name": "D"},
        {"meter_type": "电", "meter_no": "D_01#", "tenant_name": "E"},
    ]
    order = [r["meter_type"] for r in sort_table_rows(fb)]
    ck("J4 兜底：已知类型 → 未知类型 → 缺失类型",
       order[:2] == ["电", "电"] and order[2] == "水" and order[3] == "煤"
       and order[4] is None, str(order))
    ck("J5 兜底：同类型内表号缺失者排最后",
       [r["meter_no"] for r in sort_table_rows(fb) if r["meter_type"] == "电"]
       == ["D_01#", None])
    ck("J6 排序不修改原列表", demo[0]["meter_no"] == "S_02#")

    # 真实数据：两端行序完全一致
    # ⚠️ 先**打破「表号前缀 ↔ 类型」的对应关系**：本库的表号是 D_（电）/ S_（水），
    #    D < S，于是「只按表号排序」的结果与「按类型排序」**恰好重合** →
    #    断言没有区分力（属等价变异）。这里把一个水表的表号改成 B_（排在 D_ 之前），
    #    这样若实现退化成「只按表号排」，水表就会跑到电表前面 → J8 立刻报红。
    # ⚠️ 必须挑**当前产出清单里仍在**的水表 —— G 组已把某个租户的历史删光，
    #    它的行已被过滤掉（改了表号也不在清单里 → 构造失效）。
    _cur = json.loads(re.search(r"const ITEMS = (\[.*?\]);",
                                c.get("/readings/handcopy?month=2026-10")
                                 .get_data(as_text=True), re.S).group(1))
    _live_water = [it["meter_no"] for it in _cur
                   if it["meter_type"] == "水" and it["meter_no"]]
    if _live_water:
        _wm = wd.fetch_all("SELECT id, meter_no FROM meters WHERE meter_no=?",
                            (_live_water[0],))
        if _wm:
            wd.execute("UPDATE meters SET meter_no='B_01#' WHERE id=?", (_wm[0]["id"],))
            print("  [--] 已把在册水表 %s 改为 B_01#（打破表号与类型的对应，赋予断言区分力）"
                  % _wm[0]["meter_no"])
    for g in ("order", "address"):
        html_j = c.get("/readings/handcopy?month=2026-10&group=%s" % g).get_data(as_text=True)
        items_j = json.loads(re.search(r"const ITEMS = (\[.*?\]);", html_j, re.S).group(1))
        page_pairs = [(it["meter_type"], it["meter_no"]) for it in items_j]
        resp_j = c.get("/api/readings/handcopy/export?month=2026-10&group=%s" % g)
        ws_j = load_workbook(io.BytesIO(resp_j.get_data())).active
        xl_pairs = [(ws_j.cell(rr, 4).value, ws_j.cell(rr, 2).value)
                    for rr in range(1, ws_j.max_row + 1)
                    if isinstance(ws_j.cell(rr, 1).value, int)]
        ck("J7 打印视图与 Excel 行序完全一致(%s)" % g, page_pairs == xl_pairs,
           "页面前3 %s vs Excel前3 %s" % (page_pairs[:3], xl_pairs[:3]))
        if g == "order":
            # 单一分组 → 全局按类型拼音升序、同类型内表号升序
            ck("J8 产出行已按类型拼音升序(%s)" % g,
               [p[0] for p in page_pairs] == sorted([p[0] for p in page_pairs],
                                                   key=lambda t: _type_sort_key(t)),
               "前5 %s" % [p[0] for p in page_pairs[:5]])
            for t in set(p[0] for p in page_pairs):
                nos = [p[1] for p in page_pairs if p[0] == t]
                ck("J9 同类型内表号升序(%s/%s)" % (g, t), nos == sorted(nos), str(nos[:6]))
        else:
            # 地址分组 → 全局行序由分组决定，**组内**才是类型→表号有序
            ck("J8 分组模式下每组内部按类型拼音升序(%s)" % g,
               all([p["meter_type"] for p in gi["rows"]]
                   == sorted([p["meter_type"] for p in gi["rows"]],
                             key=lambda t: _type_sort_key(t))
                   for gi in _groups_of(items_j)),
               "分组: %s" % [(gi["group_title"],
                              [p["meter_type"] for p in gi["rows"]][:4])
                             for gi in _groups_of(items_j)])
            for gi in _groups_of(items_j):
                gp = [(it["meter_type"], it["meter_no"]) for it in gi["rows"]]
                for t in set(p[0] for p in gp):
                    nos = [p[1] for p in gp if p[0] == t]
                    ck("J9 组内同类型表号升序(%s/%s/%s)" % (g, gi["group_title"], t),
                       nos == sorted(nos), str(nos[:6]))

    # 导出抄表单（第三个产出）也走同一排序。
    # ⚠️ 双重构造，缺一不可：
    #   ① 打乱 SQL 自带的 ORDER BY（reading_date DESC, meter_no）——
    #      本库同月的记录 reading_date 相同，SQL 顺序恰好是 meter_no 升序，
    #      与目标排序重合 → 「不排序」也能通过（等价变异）。
    #   ② 打破「表号前缀 ↔ 类型」的对应 —— 必须挑**2026-10 有抄表记录**的水表
    #      （否则它不在导出抄表单的行里，构造无效）；且该记录的 reading_date
    #      必须是「日期倒序」里排在最前的那批（10-31），否则它会落到 SQL 排序的
    #      后段，「不排序」时的前段类型序列仍恰好满足拼音序 → 断言无区分力。
    _rm = wd.fetch_all("""SELECT m.id AS mid, m.meter_no FROM meters m
                          JOIN meter_readings mr ON mr.meter_id = m.id
                          WHERE m.meter_type='水'
                            AND substr(mr.reading_date,1,7)='2026-10'
                            AND mr.reading_date = '2026-10-31' LIMIT 1""")
    _mid = _rm[0]["mid"] if _rm else None
    # 打乱 SQL 自带 ORDER BY 的第一键（reading_date DESC）：
    # 改 6 条记录的抄表日期，但**排除** A_01# 那条（它要留在 10-31 段的最前，
    # 否则「不排序」时的前段类型序列仍恰好满足拼音序 → 断言无区分力）
    _rd = wd.fetch_all("""SELECT mr.id FROM meter_readings mr
                          WHERE substr(mr.reading_date,1,7)='2026-10'
                            AND mr.meter_id <> ?
                          ORDER BY mr.id LIMIT 6""", (_mid if _mid else -1,))
    for _i, _row in enumerate(_rd):
        wd.execute("UPDATE meter_readings SET reading_date=? WHERE id=?",
                   ("2026-10-%02d" % (28 - _i * 3), _row["id"]))
    if _rm:
        wd.execute("UPDATE meters SET meter_no='A_01#' WHERE id=?", (_mid,))
        print("  [--] 已把有抄表记录的水表 %s 改为 A_01#（赋予导出抄表单断言区分力）"
              % _rm[0]["meter_no"])
    resp_j2 = c.get("/api/readings/export?month=2026-10")
    ws_j2 = load_workbook(io.BytesIO(resp_j2.get_data())).active
    types_j2 = [ws_j2.cell(rr, 3).value for rr in range(1, ws_j2.max_row + 1)
                if isinstance(ws_j2.cell(rr, 1).value, int)]
    ck("J10 导出抄表单也按类型拼音升序",
       types_j2 == sorted(types_j2, key=lambda t: _type_sort_key(t)),
       str(types_j2[:6]))
    ck("J11 导出抄表单首个类型为「电」（拼音序在前）",
       types_j2 and types_j2[0] == "电", str(types_j2[:3]))
    # 确认 SQL 自带顺序确实已被打乱（否则 J10/J11 无区分力）
    _raw_j = wd.fetch_all("""SELECT DISTINCT reading_date FROM meter_readings
                             WHERE substr(reading_date,1,7)='2026-10'""")
    ck("J12 已打乱 SQL 自带顺序（断言具备区分力）",
       len(_raw_j) > 1, "日期种类: %d" % len(_raw_j))

shutil.rmtree(WORK, ignore_errors=True)
_after = os.path.getsize(LIVE) if os.path.isfile(LIVE) else 0
print("\n线上库字节数核对: %d -> %d %s" % (_before_size, _after,
                                          "未变 ✔" if _before_size == _after else "**变化！**"))
if _before_size != _after:
    FAIL += 1
    FAILURES.append("线上库被改动")

print("\n" + "=" * 70)
print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
if FAILURES:
    print("失败项：")
    for f in FAILURES:
        print("  - " + f)
print("=" * 70)
sys.exit(1 if FAIL else 0)
