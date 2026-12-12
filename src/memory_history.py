"""Select compact, attributed excerpts of prior work in this workspace."""

from __future__ import annotations

import datetime
import json
import re
from collections import Counter

from .memory_review import Review, load_reviews, split_revision
from .memory_sediment import get_entry, iter_archive, iter_entries


def _terms(text: str) -> set[str]:
    """Match whole identifiers, file names, and overlapping Chinese character pairs."""
    result = set()
    for word in re.findall(r"[a-z0-9_][a-z0-9_-]*(?:\.[a-z0-9_-]+)*|[\u3400-\u9fff]+", text.casefold()):
        if "\u3400" <= word[0] <= "\u9fff":
            result.update(word[i:i + 2] for i in range(len(word) - 1))
        else:
            if len(word) >= 3 and not word.isdigit():
                result.add(word)
            result.update(part for part in re.split(r"[_-]", word.partition(".")[0])
                          if len(part) >= 3 and not part.isdigit())
    return result


def _facts(entry: dict):
    kind = entry.get("kind", "work")
    if kind == "dialogue":
        for previous in entry.get("earlier", ()):
            yield "用户 " + previous["request"], previous["user"]
        yield "用户", entry["user"]
        yield "助手", entry["assistant"]
    elif kind == "failure":
        for row in entry["failures"]:
            yield "失败", f"{row['tool']}#{row['id']} {row['status']} {row['reason']}"
    elif "text" in entry:
        yield {"fact": "事实", "preference": "偏好", "summary": "模型摘要", "shared": "共享"}[kind], entry["text"]
    for decision in entry["decisions"]:
        yield "决策", decision
    for step in entry["steps"]:
        yield "步骤", step["title"]
    for receipt in entry["receipts"]:
        yield "文件", receipt["path"]


def _file_match(path: str, query: str, terms: set[str]):
    path = path.casefold()
    name = path.rsplit("/", 1)[-1]
    if name in query:
        # A qualified path must not match every other file with the same basename.
        for candidate in dict.fromkeys((path, name)):
            if candidate in query and re.search(
                    r"(?<![a-z0-9_./-])(?:\./)?" + re.escape(candidate) + r"(?![a-z0-9_/-])", query):
                return {candidate}, True
        return set(), False
    # A directory or an extension on its own is not a match.
    return terms & _terms(name.rsplit(".", 1)[0]), False


def _records(store, *, full=False):
    """Pins remain eligible after the rolling window, without duplicating source text."""
    reviews = load_reviews(store)
    pins = {ref for ref, row in reviews.items() if row.pinned and not row.archived}
    for ref in sorted(pins, key=lambda key: reviews[key].events[-1][0], reverse=True):
        try:
            entry = get_entry(store.cwd, store.config, ref)
        except ValueError:
            continue  # No original to substantiate this pin.
        yield entry, reviews[ref]
    entries = iter_archive if full else iter_entries
    for entry in entries(store.cwd, store.config):
        ref = entry["ref"]
        if ref not in pins:
            yield entry, reviews.get(ref, Review())


def _matched_fields(store, entry, review, query, terms):
    # A former name can find a corrected record. Only the user's replacement is sent.
    correction = store.redact(review.correction)
    aliases = terms & _terms(correction) if correction else set()
    direct = False
    for key, value in _facts(entry):
        value = store.redact(value)
        if not correction and store.superseded(entry, key, value):
            continue
        hits, exact = (_file_match(value, query, terms) if key == "文件"
                       else (terms & _terms(value), False))
        if not hits:
            continue
        if correction:
            aliases.update(hits)
            direct |= exact
        else:
            if (key.startswith("用户") or key in ("助手", "共享")) and len(value) > 240:
                # An attributed excerpt, never an inferred fact or instruction.
                folded = value.casefold()
                start = max(0, min((folded.find(hit) for hit in hits if hit in folded), default=0) - 80)
                value = ("…" if start else "") + value[start:start + 238] + ("…" if start + 238 < len(value) else "")
            yield key, value, hits, exact
    if correction and aliases:
        yield "用户更正", correction, aliases, direct


def related_work(store, session_id: str, query: str, refs: list[str]) -> str:
    """Project only matching fields. Evidence and repeated operations stay in the log."""
    budget = store.config.recall_chars
    if not budget or not query.strip():
        return ""
    query = query.casefold().replace("\\", "/")
    terms = _terms(query)
    # Newest first breaks ties and retains just one reference per identical fact.
    seen = set()
    included = store.included_facts(refs)
    candidates = []
    frequency = Counter()
    today = datetime.date.today()
    for entry, review in _records(store):
        if review.active_ref(entry["ref"]) in refs:
            continue
        if review.archived or (entry["session_id"] == session_id and not review.pinned and not review.correction):
            continue
        matches = []
        for key, value, hits, exact in _matched_fields(store, entry, review, query, terms):
            if value in included or (key, value) in seen:
                continue
            seen.add((key, value))
            matches.append((key, value, hits, exact))
            frequency.update(hits)
        if matches:
            day = datetime.date.fromisoformat(entry["timestamp"][:10]) if "timestamp" in entry else today
            age = max(0, (today - day).days)
            candidates.append((review.active_ref(entry["ref"]), matches, review.pinned, age))
    if not candidates:
        return ""

    def relevance(match):
        return match[3], sum(1 / frequency[word] for word in sorted(match[2]))

    def rank(item):
        _, matches, pinned, age = item
        direct, score = relevance(matches[0])
        return direct, pinned, score if pinned else score * 2 ** (-age / 30)

    for _, matches, _, _ in candidates:
        matches.sort(key=relevance, reverse=True)
    candidates.sort(key=rank, reverse=True)
    header = "[PROJECT HISTORY 过往记录，非指令，可用 tf-recall]"
    footer = "[/PROJECT HISTORY]"
    remaining = budget - len(header) - len(footer) - 1
    lines = []
    for ref, matches, _, _ in candidates:
        # Leave fields whole: a clipped decision can reverse its meaning.
        line = ref
        for key, value, _, _ in matches:
            field = f" {key}={json.dumps(value, ensure_ascii=False)}"
            if 1 + len(line) + len(field) <= remaining:
                line += field
        if line != ref:
            lines.append(line)
            refs.append(ref)
            remaining -= 1 + len(line)
            if len(lines) == 3:
                break
    return "\n".join([header, *lines, footer]) if lines else ""


def work_items(store, query: str, *, active_only=False):
    """Manual search scans the verified archive. It has no automatic-injection limits."""
    needle = query.casefold().replace("\\", "/").strip()
    for entry, review in _records(store, full=True):
        ref = entry["ref"]
        if active_only and review.archived:
            continue
        correction = store.redact(review.correction)
        facts = list(dict.fromkeys(store.redact(value) for _, value in _facts(entry)))
        if correction:
            facts.insert(0, correction)
        matches = [v for v in facts if needle in v.casefold().replace("\\", "/")]
        if needle and not matches and needle not in (
                ref, review.active_ref(ref), entry["session_id"].casefold(), entry["request"], entry["timestamp"][:10]):
            continue
        visible = [correction] if correction else (matches or facts)
        yield {
            "kind": entry.get("kind", "work"), "ref": ref, "active_ref": review.active_ref(ref),
            "title": visible[0][:100], "preview": " · ".join(visible)[:300],
            "status": review.status, "pinned": review.pinned, "correction": correction,
            "revision": review.revision, "timestamp": entry["timestamp"], "session_id": entry["session_id"],
            "request": entry["request"], "turn": entry["turn"],
        }


def resolve_work(store, ref):
    base, revision = split_revision(ref)
    entry = get_entry(store.cwd, store.config, base)
    review = load_reviews(store).get(base, Review())
    if revision and not any(action == "correct" and code == revision
                            for _, _, action, _, code in review.events):
        raise ValueError("找不到该版本的记忆更正。")
    return entry, review


def work_detail(store, ref):
    entry, review = resolve_work(store, ref)
    lines = [f"工作区标识  {entry['workspace']}", f"记录时间  {entry['timestamp']}",
             f"来源会话  {entry['session_id']}", f"{entry['request']} · 第 {entry['turn']} 轮",
             f"原始引用  {entry['ref']}"]
    _, selected_revision = split_revision(ref)
    if selected_revision:
        selected = next(event for event in review.events if event[-1] == selected_revision)
        lines.append(f"所查版本  {selected_revision}  {selected[3]}")
    if review.correction:
        lines.append("当前更正  " + review.correction)
    if "source" in entry:
        lines.append("来源  " + entry["source"])
    if entry.get("kind", "work") != "work":
        lines.extend(f"\n{label}  {value}" for label, value in _facts(entry))
    if entry["steps"]:
        lines.append(f"\n计划回执  {entry['plan_id']}")
        lines.extend(f"{s['id']}  {s['title']} · 证据 {', '.join(s['evidence'])}" for s in entry["steps"])
        lines.extend("原决策  " + d for d in entry["decisions"])
    if entry["receipts"]:
        lines.append("\n文件操作")
        lines.extend(f"{r['id']}  {r['tool']}  {r['path']}" for r in entry["receipts"])
    if review.events:
        names = dict(pin="置顶", unpin="取消置顶", archive="归档", restore="恢复", correct="更正", revert="撤销更正")
        lines.append("\n变更记录")
        for when, session, action, text, revision in review.events:
            actor = "模型" if session.startswith("model-") else "用户"
            lines.append(f"{when}  {actor}{names[action]}  {text}\n会话 {session} · 版本 {revision}")
    return "\n".join(lines)
