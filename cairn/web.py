"""Loopback UI for browsing Cairn journals and archiving Issues."""

from argparse import Namespace
from collections import defaultdict, deque
from hmac import compare_digest
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
import re
from secrets import token_urlsafe
from urllib.parse import parse_qs, urlencode, urlsplit

from cairn.errors import JournalError, SourceError
from cairn.models import ISSUE_ID, RECORD_REF, current_target, latest_field, latest_reopen, latest_verification, recheck_origin, verification_pending
from cairn.sources import describe_evidence, load_sources
from cairn.store import downstream_parents, effective_refs, issue_ids, read_issue, reference_edges, reference_issue, reference_updates, set_archived
from cairn.views import brief, scope_label


ASSETS = Path(__file__).with_name("web_assets")
MIME = {"cairn.css": "text/css", "cairn.js": "text/javascript"}
STATUS_TEXT = {"active": "进行中", "open": "待处理", "paused": "已暂停", "closed": "已结案"}
STATUS_ORDER = {status: index for index, status in enumerate(STATUS_TEXT)}
KIND_TEXT = {"note": "记录", "snapshot": "快照", "tag": "打标", "undo": "撤回"}


def issue_url(issue, **query):
    return "/issue/" + issue + ("?" + urlencode(query) if query else "")


def record_link(ref):
    match = RECORD_REF.fullmatch(ref)
    label = f"<code>{escape(ref)}</code>"
    if not match:
        return label
    return f'<a href="{escape(issue_url(match[1], rev=ref))}#record">{label}</a>'


def entry_title(entry):
    data = entry.data
    if "ref_repair" in data:
        return f"修复 {data['ref_repair']['target']} 的引用"
    if "archived" in data:
        return "归档工单" if data["archived"] else "恢复工单"
    for key in ("issue_judgment", "judgment", "counterexample", "title", "next", "name", "label"):
        if data.get(key):
            return data[key].strip().split("\n", 1)[0]
    return entry.note.strip().split("\n", 1)[0] or KIND_TEXT[entry.kind]


def page(title, content):
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · Cairn</title><link rel="stylesheet" href="/assets/cairn.css">
<script src="/assets/cairn.js" defer></script></head><body>{content}</body></html>"""


def sidebar(summaries, selected, archived):
    rows = []
    for issue, title, status, is_archived in summaries:
        if is_archived != archived:
            continue
        current = ' aria-current="page"' if issue == selected else ""
        rows.append(f"""<a class="issue-link" href="{issue_url(issue)}"{current}>
            <span class="issue-key">{issue}<i class="status-dot {escape(status)}"></i></span>
            <span class="issue-title">{escape(title)}</span></a>""")
    mode = "归档" if archived else "工单"
    return f"""<aside class="sidebar">
        <a class="brand" href="/"><span class="brand-icon" aria-hidden="true"><i></i><i></i><i></i></span>Cairn</a>
        <nav class="side-tabs" aria-label="工单视图">
            <a href="/" {'aria-current="page"' if not archived else ''}>工单</a>
            <a href="/?archived=1" {'aria-current="page"' if archived else ''}>归档</a>
        </nav>
        <label class="search"><span class="sr-only">筛选{mode}</span><input type="search" placeholder="筛选编号或标题…" data-filter></label>
        <nav class="issue-list" aria-label="{mode}">{''.join(rows) or '<p class="muted">这里还没有工单。</p>'}</nav>
        <p class="muted filter-empty" hidden>没有匹配的工单。</p></aside>"""


def graph_layers(refs, edges):
    incoming = dict.fromkeys(refs, 0)
    outgoing = defaultdict(list)
    for upstream, child in edges:
        incoming[child.ref] += 1
        outgoing[upstream.ref].append(child.ref)
    layers = dict.fromkeys(refs, 0)
    pending = deque(ref for ref in refs if incoming[ref] == 0)
    while pending:
        parent = pending.popleft()
        for child in outgoing[parent]:
            layers[child] = max(layers[child], layers[parent] + 1)
            incoming[child] -= 1
            if incoming[child] == 0:
                pending.append(child)
    return layers


def render_graph(issue, entries, selected, focused, check, project_edges, local_edges):
    reachable = downstream_parents(project_edges, selected.ref)
    edges = [(a, b) for a, b in project_edges if a.ref in reachable and b.ref in reachable] if focused else local_edges
    connected = {entry.ref: entry for pair in edges for entry in pair}
    if selected.is_reference_record:
        connected.setdefault(selected.ref, selected)

    columns = defaultdict(list)
    layers = graph_layers(connected, edges)
    check_query = {"check": 1} if check else {}
    selected_mode = {"downstream": 1} if focused else {}
    local_refs = {entry.ref for entry in entries}
    for entry in connected.values():
        selected_attr = ' aria-current="true"' if entry.ref == selected.ref else ""
        state = " downstream" if entry.ref in reachable and entry.ref != selected.ref else ""
        target = entry.data.get("target") or "Issue 通用"
        url = issue_url(reference_issue(entry.ref), rev=entry.ref, **check_query, **selected_mode)
        cross = '<span class="node-cross">跨单</span>' if entry.ref not in local_refs else ""
        columns[layers[entry.ref]].append(f"""<a class="graph-node{state}" data-node="{entry.ref}" href="{escape(url)}#graph"{selected_attr}>
            <span class="node-ref">{entry.ref}{cross}</span><strong>{escape(entry_title(entry))}</strong>
            <span class="node-scope">{escape(target)}</span></a>""")
    lanes = "".join(
        f'<div class="graph-lane"><span class="lane-label">{"起点" if layer == 0 else f"第 {layer} 层"}</span>'
        + "".join(nodes) + "</div>" for layer, nodes in sorted(columns.items())
    )
    markers = "".join(
        f'<span data-from="{a.ref}" data-to="{b.ref}"'
        + (' data-cross="true"' if reference_issue(a.ref) != reference_issue(b.ref) else "") + "></span>"
        for a, b in edges
    )
    if edges:
        links = "".join(f"<li>{record_link(a.ref)} → {record_link(b.ref)}</li>" for a, b in edges)
        textual = f'<details class="edge-text"><summary>查看 {len(edges)} 条引用关系</summary><ul>{links}</ul></details>'
    else:
        textual = '<p class="graph-empty">没有已登记的引用。使用 <code>record --ref</code> 关联上游记录。</p>'
    selected_query = {"rev": selected.ref, **check_query}
    all_url = escape(issue_url(issue, **selected_query))
    focus_url = escape(issue_url(issue, **selected_query, downstream=1))
    return f"""<section class="panel graph-panel" id="graph">
        <div class="panel-head"><div><h2>引用链</h2><p>上游 <span aria-hidden="true">→</span> 下游 · {len(connected)} 条记录 · {len(edges)} 条引用</p></div>
            <nav class="pills" aria-label="图谱范围">
                <a href="{all_url}#graph" {'aria-current="page"' if not focused else ''}>本单与近邻</a>
                <a href="{focus_url}#graph" {'aria-current="page"' if focused else ''}>所选记录的下游</a>
            </nav></div>
        <div class="graph-scroll" tabindex="0" aria-label="引用链图，可横向滚动"><div class="graph-stage">
            <canvas aria-hidden="true"></canvas><div class="graph-columns">{lanes}</div><template>{markers}</template>
        </div></div>
        <div class="graph-footer"><span><i></i> 选中记录</span><span><i></i> 下游记录</span><a href="#record">查看选中记录 ↓</a></div>
        {textual}</section>"""


def render_brief(root, issue, entries, check):
    output, errors = StringIO(), StringIO()
    options = Namespace(root=root, issue=issue, at=None, since=None, check_evidence=check, strict=False, limit=8)
    brief(options, entries, output=output, error_output=errors)
    blocks = []
    for line in output.getvalue().splitlines()[2:]:
        line = escape(line)
        if line.startswith("## "):
            blocks.append(f"<h3>{line[3:]}</h3>")
        elif line.strip():
            line = re.sub(r"`([^`]+)`", lambda token: record_link(token[1]) if RECORD_REF.fullmatch(token[1])
                          else f"<code>{token[1]}</code>", line.strip())
            blocks.append(f'<p class="{"bullet" if line.startswith("- ") else ""}">{line.removeprefix("- ")}</p>')
    if errors.getvalue():
        blocks.insert(0, f'<p class="warning">{escape(errors.getvalue())}</p>')
    return "".join(blocks)


def render_evidence(root, entry, check):
    locators = entry.data.get("evidence", [])
    if not locators:
        return '<p class="muted">这条记录没有登记证据。</p>'
    sources = {}
    warning = ""
    try:
        sources = load_sources(root)
    except (SourceError, OSError, UnicodeError) as error:
        warning = f'<p class="warning">{escape(str(error))}</p>'
    cards = []
    for locator in locators:
        excerpt = entry.data.get("evidence_excerpts", {}).get(locator)
        description, valid = describe_evidence(locator, sources, check, excerpt)
        reported = description.split(" · ", 1)[0]
        excerpt_html = f'<pre class="excerpt">{escape(excerpt)}</pre>' if isinstance(excerpt, str) else ""
        tone = "pass" if valid else "neutral" if valid is None else "warning"
        cards.append(f'<div class="evidence"><code class="{tone}">{escape(reported)}</code>{excerpt_html}</div>')
    return warning + "".join(cards)


def render_issue(root, issue, journals, query, csrf):
    entries = journals[issue]
    archived = latest_field(entries, "archived", False)
    title = latest_field(entries, "title")
    status = latest_field(entries, "status", "open")
    target = current_target(entries)
    reopen = latest_reopen(entries)
    review = latest_verification(entries)
    needs_review = verification_pending(entries, review, reopen)
    recheck_ref = recheck_origin(entries, reopen) if reopen else None
    selected_ref = query.get("rev", recheck_ref if needs_review else None)
    selected = next((entry for entry in entries if entry.ref == selected_ref), None)
    if selected_ref and selected is None:
        raise JournalError(f"找不到记录 {selected_ref}。")
    local_refs = {entry.ref for entry in entries}
    project_edges = list(reference_edges(entry for journal in journals.values() for entry in journal))
    local_edges = [(a, b) for a, b in project_edges if a.ref in local_refs or b.ref in local_refs]
    if selected is None:
        selected = next((entry for edge in local_edges for entry in edge if entry.ref in local_refs), entries[-1])
    check = query.get("check") == "1"
    focused = query.get("downstream") == "1"
    review_badge = '<span class="badge attention">待复核</span>' if needs_review else ""
    if review and not needs_review:
        review_data = review.data["verification"]
        reviewed = review_data.get("reviewed_ref") or "审阅版本未登记"
        review_badge = f'<span class="badge">{escape(review_data["verdict"])} · {escape(reviewed)}</span>'
    archive_badge = '<span class="badge attention">已归档</span>' if archived else ""
    action = "restore" if archived else "archive"
    label = "恢复工单" if archived else "归档工单"
    explanation = "恢复后会重新显示在工单列表。" if archived else "归档后移出工单列表，历史记录可查，可在归档列表恢复。"
    details_link = escape(issue_url(issue, rev=selected.ref, **({"downstream": 1} if focused else {})))
    history = []
    for entry in reversed(entries):
        url = escape(issue_url(issue, rev=entry.ref, **({"check": 1} if check else {})))
        is_selected = ' aria-current="true"' if entry.ref == selected.ref else ""
        kind = "引用修复" if "ref_repair" in entry.data else KIND_TEXT[entry.kind]
        history.append(f'<a class="revision" href="{url}#record"{is_selected}>'
                       f'<code>{entry.ref}</code><span>{escape(entry_title(entry))}</span>'
                       f'<small>{kind}</small></a>')
    fields = []
    for key, name in (("issue_judgment", "Issue 级判断"), ("judgment", "判断"), ("counterexample", "反例"),
                      ("next", "下一步"), ("decision", "改变决定的条件"), ("recheck_of", "复查起点")):
        if selected.data.get(key):
            fields.append(f'<dt>{name}</dt><dd>{escape(selected.data[key])}</dd>')
    review_data = selected.data.get("verification")
    if review_data:
        verified_ref = review_data.get("reviewed_ref") or "未登记"
        fields.append(f'<dt>验收</dt><dd>{escape(review_data["verdict"])} · 审阅 {escape(verified_ref)}</dd>')
    repair = selected.data.get("ref_repair")
    if repair:
        fields.append(f'<dt>修订</dt><dd>{record_link(repair["target"])}</dd>')
        fields.append(f'<dt>原因</dt><dd>{escape(repair["reason"])}</dd>')
        for key, label in (("before_refs", "修复前引用"), ("after_refs", "修复后引用")):
            links = "、".join(record_link(ref) for ref in repair[key]) or "无"
            fields.append(f"<dt>{label}</dt><dd>{links}</dd>")
        for key, label in (("before_sha256", "修复前 SHA-256"), ("after_sha256", "修复后 SHA-256")):
            fields.append(f'<dt>{label}</dt><dd><code class="hash">{escape(repair[key])}</code></dd>')
    selected_refs = effective_refs(entries).get(selected.ref, [])
    if selected_refs:
        links = "、".join(record_link(ref) for ref in selected_refs)
        fields.append(f"<dt>上游</dt><dd>{links}</dd>")
        for ref in selected_refs:
            match = RECORD_REF.fullmatch(ref)
            if not match or match[1] == issue:
                continue
            try:
                updates = reference_updates(journals.get(match[1], []), ref)
            except JournalError:
                fields.append(f'<dt class="warning">引用记录不可用</dt><dd>{record_link(ref)}</dd>')
                continue
            for updated, scope in updates:
                fields.append(f'<dt class="warning">同范围判断有更新</dt>'
                              f'<dd>{record_link(ref)} → {record_link(updated)} · {escape(scope)}</dd>')
    note = f'<pre class="entry-note">{escape(selected.note)}</pre>' if selected.note.strip() else ""
    return f"""<header class="issue-header">
        <div class="issue-meta"><code>{issue}</code><span class="badge"><i class="status-dot {escape(status)}"></i>{escape(STATUS_TEXT.get(status, status))}</span>
            {review_badge}{archive_badge}</div>
        <h1>{escape(title)}</h1><p class="target-line">{escape(target or "目标未设定")}<span>当前版本 <code>{entries[-1].ref}</code></span></p>
        </header>
        {render_graph(issue, entries, selected, focused, check, project_edges, local_edges)}
        <div class="details-grid">
            <section class="panel brief"><div class="panel-head"><h2>交接简报</h2></div>{render_brief(root, issue, entries, check)}</section>
            <section class="panel record" id="record">
                <div class="panel-head"><div><h2>{selected.ref}</h2><p>{escape(scope_label(selected, target))} · {KIND_TEXT[selected.kind]}</p></div>
                    <a class="button" href="{details_link}&amp;check=1#record">校验证据</a></div>
                <h3>{escape(entry_title(selected))}</h3><dl>{''.join(fields)}</dl>{note}
                <h3>证据</h3>{render_evidence(root, selected, check)}
                <h3>记录 SHA‑256</h3><code class="hash">{selected.digest}</code>
                <p class="muted record-path"><code>{escape(selected.path.relative_to(root).as_posix())}</code></p>
            </section>
        </div>
        <section class="panel history"><div class="panel-head"><h2>修订历史</h2><p>{len(entries)} 条</p></div>{''.join(history)}</section>
        <details class="archive"><summary>{label}</summary><p>{explanation}</p>
            <form action="{issue_url(issue)}/archive" method="post">
                <input type="hidden" name="csrf" value="{csrf}">
                <input type="hidden" name="expect" value="{entries[-1].ref}">
                <input type="hidden" name="action" value="{action}">
                <button class="button" type="submit">确认{label}</button>
            </form></details>"""


class CairnHandler(BaseHTTPRequestHandler):
    timeout = 10

    def reply(self, status, body, media="text/html", location=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", media + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; form-action 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        self.wfile.write(data)

    def problem(self, status, message):
        self.reply(status, page("请求未完成", f'<main class="error"><a href="/">返回工单</a>'
                               f'<h1>请求未完成</h1><p>{escape(message)}</p></main>'))

    def allowed_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        if not self.allowed_host():
            return self.problem(403, "请通过本机地址打开 Cairn。")
        url = urlsplit(self.path)
        if url.path.startswith("/assets/"):
            name = url.path.removeprefix("/assets/")
            if name in MIME:
                return self.reply(200, (ASSETS / name).read_bytes(), MIME[name])
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        match = re.fullmatch(r"/issue/(" + ISSUE_ID.pattern + ")", url.path)
        if not match and url.path != "/":
            return self.problem(404, "页面不存在。")
        root = self.server.root
        try:
            summaries = []
            selected = match[1] if match else None
            journals = {}
            for issue in issue_ids(root):
                entries = read_issue(root, issue)
                if entries:
                    journals[issue] = entries
                    archived = bool(latest_field(entries, "archived", False))
                    summaries.append((issue, latest_field(entries, "title"), latest_field(entries, "status", "open"), archived))
            summaries.sort(key=lambda row: (STATUS_ORDER.get(row[2], 4), row[0]))
            if selected and selected not in journals:
                return self.problem(404, f"找不到 Issue {selected}。")
            if not selected:
                archived = query.get("archived") == "1"
                first = next((row for row in summaries if row[3] == archived), None)
                if first:
                    return self.reply(303, "", location=issue_url(first[0]))
                content = '<div class="empty"><h1>暂无归档工单</h1></div>' if archived else (
                    '<div class="empty"><h1>暂无工单</h1><p>用 <code>record --create</code> 创建第一张工单。</p></div>'
                )
                title = "工单"
            else:
                selected_entries = journals[selected]
                archived = bool(latest_field(selected_entries, "archived", False))
                title = latest_field(selected_entries, "title")
                content = render_issue(root, selected, journals, query, self.server.csrf)
        except (OSError, UnicodeError, JournalError, SourceError) as error:
            return self.problem(400, str(error))
        self.reply(200, page(title, sidebar(summaries, selected, archived) + f'<main>{content}</main>'))

    def do_POST(self):
        if not self.allowed_host():
            return self.problem(403, "请通过本机地址打开 Cairn。")
        match = re.fullmatch(r"/issue/(" + ISSUE_ID.pattern + ")/archive", self.path)
        if not match:
            return self.problem(404, "页面不存在。")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError
            form = parse_qs(self.rfile.read(length).decode("utf-8"))
            csrf, expect, action = (form[key][0] for key in ("csrf", "expect", "action"))
        except (KeyError, ValueError):
            return self.problem(400, "归档请求不完整。")
        if not compare_digest(csrf.encode("utf-8"), self.server.csrf.encode("utf-8")):
            return self.problem(403, "请刷新工单页面后再提交。")
        if action not in ("archive", "restore"):
            return self.problem(400, "无效的归档操作。")
        try:
            set_archived(self.server.root, match[1], expect, action == "archive")
        except (JournalError, OSError, UnicodeError) as error:
            return self.problem(409, str(error))
        self.reply(303, "", location=issue_url(match[1]))


def serve(root: Path, port: int):
    with ThreadingHTTPServer(("127.0.0.1", port), CairnHandler) as server:
        server.root = root
        server.csrf = token_urlsafe(32)
        print(f"Cairn WebUI · http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
