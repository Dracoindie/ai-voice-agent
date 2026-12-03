"""Self-improving loop, with a human in control.

1. analyze   - collect questions the knowledge base couldn't answer and reasons
               calls were escalated, and group them into recurring themes
2. propose   - for a theme, draft a knowledge-base entry and a regression test
3. edit      - a staff member writes the approved answer (the loop never
               invents clinic facts)
4. validate  - check the draft config in a sandbox copy of the knowledge base:
               the new entry answers the theme's questions, every existing
               regression still passes, out-of-scope questions are still refused,
               and the text has no personal data
5. approve   - a named human approves; the current KB is snapshotted first, then
               the entry and its regression test are written
6. rollback  - restore any earlier snapshot in one step

Nothing reaches production behaviour without step 5.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shared.config import ROOT
from shared.kb import KnowledgeBase, tokenize
from shared.pii import redact

PLACEHOLDER = "[[Staff: write the approved answer here]]"
DEFAULT_REGRESSIONS = ROOT / "tests" / "regressions" / "kb_regressions.json"
DEFAULT_OUT_OF_SCOPE = ROOT / "tests" / "regressions" / "out_of_scope.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40] or "entry"


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _similarity(toks: set[str], cluster: dict[str, Any]) -> float:
    """Jaccard against the whole theme, or a strong overlap (two or more shared
    words) with the question that started it, so short paraphrases group."""
    seed = cluster["_seed"]
    shared = len(toks & seed)
    shortest = min(len(toks), len(seed))
    # two shared words, or one shared word between two very short questions ("MRI scans" / "is MRI available")
    overlap = shared / shortest if shared >= 2 or (shared == 1 and shortest <= 2) else 0.0
    return max(_jaccard(toks, cluster["_tokens"]), overlap * 0.7)


class ImprovementError(Exception):
    pass


class ImprovementLoop:
    def __init__(
        self,
        service: Any,
        kb_dir: str | Path,
        versions_dir: str | Path,
        regressions_path: str | Path = DEFAULT_REGRESSIONS,
        out_of_scope_path: str | Path = DEFAULT_OUT_OF_SCOPE,
    ) -> None:
        self.service = service
        self.db = service.db
        self.kb_dir = Path(kb_dir)
        self.learned_dir = self.kb_dir / "learned"
        self.versions_dir = Path(versions_dir)
        self.regressions_path = Path(regressions_path)
        self.out_of_scope_path = Path(out_of_scope_path)
        self.learned_dir.mkdir(parents=True, exist_ok=True)
        self.versions_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- analyze
    def analyze(self, min_count: int = 1) -> list[dict[str, Any]]:
        conn = self.db.connect()
        items: list[tuple[str, str]] = []
        for r in conn.execute("SELECT query FROM kb_gaps ORDER BY at DESC LIMIT 1000").fetchall():
            items.append(("kb_gap", r["query"]))
        for r in conn.execute(
            "SELECT reason FROM handoffs WHERE status != 'resolved' ORDER BY created_at DESC LIMIT 500"
        ).fetchall():
            items.append(("escalation", r["reason"]))
        clusters: list[dict[str, Any]] = []
        for source, text in items:
            toks = set(tokenize(text))
            if not toks:
                continue
            best, best_sim = None, 0.0
            for c in clusters:
                sim = _similarity(toks, c)
                if sim > best_sim:
                    best, best_sim = c, sim
            if best is not None and best_sim >= 0.34:
                best["examples"].append(text)
                best["_counter"].update(toks)
                best["_tokens"] |= toks
                best["sources"][source] = best["sources"].get(source, 0) + 1
            else:
                clusters.append({
                    "examples": [text], "_tokens": set(toks), "_seed": set(toks), "_counter": Counter(toks), "sources": {source: 1},
                })
        themes = []
        for c in clusters:
            if len(c["examples"]) < min_count:
                continue
            keywords = [w for w, _ in c["_counter"].most_common(3)]
            unique = list(dict.fromkeys(c["examples"]))
            themes.append({
                "theme": " / ".join(keywords),
                "key": "-".join(sorted(keywords)),
                "count": len(c["examples"]),
                "sources": c["sources"],
                "examples": unique[:6],
                "keywords": keywords,
            })
        themes.sort(key=lambda t: t["count"], reverse=True)
        return themes

    # ------------------------------------------------------------- propose
    def propose(self, theme: dict[str, Any]) -> dict[str, Any]:
        existing = self.db.connect().execute(
            "SELECT id FROM improvements WHERE theme = ? AND status IN ('proposed', 'validated', 'failed_validation')",
            (theme["theme"],),
        ).fetchone()
        if existing:
            return self.get(existing["id"])
        slug = _slug(theme["theme"])
        title = theme["examples"][0].strip().rstrip("?").capitalize()[:80]
        proposal = {
            "theme": theme["theme"],
            "count": theme["count"],
            "sources": theme["sources"],
            "examples": theme["examples"],
            "fix_type": "knowledge_base",
            "recommendation": (
                f"{theme['count']} caller question(s) about '{theme['theme']}' could not be answered from the "
                "approved knowledge base. Add an approved entry, or confirm the clinic doesn't offer this so "
                "Asha can say so clearly."
            ),
            "draft": {
                "doc_id": f"learned-{slug}",
                "file": f"learned/{slug}.md",
                "title": title,
                "answer": PLACEHOLDER,
            },
            "regression_test": {
                "queries": theme["examples"][:4],
                "expect_doc": f"learned-{slug}",
            },
        }
        now = _now()
        with self.db.write_lock:
            cur = self.db.connect().execute(
                "INSERT INTO improvements (theme, status, proposal, created_at, updated_at) VALUES (?, 'proposed', ?, ?, ?)",
                (theme["theme"], json.dumps(proposal, ensure_ascii=False), now, now),
            )
        return self.get(cur.lastrowid)

    def propose_all(self, min_count: int = 1) -> list[dict[str, Any]]:
        return [self.propose(t) for t in self.analyze(min_count)]

    # ---------------------------------------------------------------- read
    def get(self, improvement_id: int) -> dict[str, Any]:
        row = self.db.connect().execute("SELECT * FROM improvements WHERE id = ?", (improvement_id,)).fetchone()
        if not row:
            raise ImprovementError("improvement not found")
        return {
            "id": row["id"],
            "theme": row["theme"],
            "status": row["status"],
            "proposal": json.loads(row["proposal"]),
            "validation": json.loads(row["validation"] or "{}"),
            "kb_version": row["kb_version"],
            "decided_by": row["decided_by"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list(self) -> list[dict[str, Any]]:
        rows = self.db.connect().execute("SELECT id FROM improvements ORDER BY id DESC").fetchall()
        return [self.get(r["id"]) for r in rows]

    def _save(self, imp: dict[str, Any], **fields: Any) -> dict[str, Any]:
        sets = ", ".join(f"{k} = ?" for k in fields) + ", updated_at = ?"
        vals = [json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in fields.values()]
        with self.db.write_lock:
            self.db.connect().execute(f"UPDATE improvements SET {sets} WHERE id = ?", (*vals, _now(), imp["id"]))
        return self.get(imp["id"])

    # ---------------------------------------------------------------- edit
    def update_draft(self, improvement_id: int, answer: str, title: str | None = None) -> dict[str, Any]:
        imp = self.get(improvement_id)
        if imp["status"] not in {"proposed", "validated", "failed_validation"}:
            raise ImprovementError(f"cannot edit an improvement that is {imp['status']}")
        proposal = imp["proposal"]
        proposal["draft"]["answer"] = " ".join(answer.split())
        if title:
            proposal["draft"]["title"] = " ".join(title.split())
        # any edit invalidates an earlier validation
        return self._save(imp, proposal=proposal, status="proposed", validation={})

    # ------------------------------------------------------------ validate
    def _draft_markdown(self, proposal: dict[str, Any], approver: str = "", improvement_id: int | None = None) -> str:
        d = proposal["draft"]
        meta = f"\n<!-- approved by {approver} on {_now()} via improvement #{improvement_id} -->" if approver else ""
        return f"---\nid: {d['doc_id']}\ntitle: {d['title']}\n---\n## {d['title']}\n{d['answer']}\n{meta}\n"

    @staticmethod
    def _hash(proposal: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(proposal["draft"], sort_keys=True).encode()).hexdigest()[:16]

    def _load_json(self, path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def validate(self, improvement_id: int) -> dict[str, Any]:
        imp = self.get(improvement_id)
        proposal = imp["proposal"]
        draft = proposal["draft"]
        checks: list[dict[str, Any]] = []

        def check(name: str, ok: bool, detail: str = "") -> None:
            checks.append({"check": name, "passed": bool(ok), "detail": detail})

        answer = draft.get("answer", "")
        check("answer written by staff", PLACEHOLDER not in answer and len(answer) >= 20,
              "replace the placeholder with the approved answer" if PLACEHOLDER in answer else "")
        check("no personal data in the answer", redact(answer) == answer)

        sandbox = KnowledgeBase(self.kb_dir, extra=[(draft["file"], self._draft_markdown(proposal))])
        for q in proposal["regression_test"]["queries"]:
            res = sandbox.answer(q)
            top = res["results"][0]["id"].split("#")[0] if res["results"] else None
            check(f"answers: {q}", res["found"] and top == draft["doc_id"],
                  f"top match: {top or 'none'} (score {res['best_score']})")

        regressions = self._load_json(self.regressions_path)
        broken = []
        for r in regressions:
            res = sandbox.answer(r["query"])
            ids = [x["id"].split("#")[0] for x in res["results"]]
            if not res["found"] or r["expect_doc"] not in ids:
                broken.append(r["query"])
        check(f"existing regressions still pass ({len(regressions)})", not broken,
              ("broken: " + "; ".join(broken[:5])) if broken else "")

        own = {q.lower() for q in proposal["regression_test"]["queries"]}
        leaks = []
        for r in self._load_json(self.out_of_scope_path):
            if r["query"].lower() in own:
                continue
            if sandbox.answer(r["query"])["found"]:
                leaks.append(r["query"])
        check("out-of-scope questions still refused", not leaks, ("now answered: " + "; ".join(leaks[:5])) if leaks else "")

        passed = all(c["passed"] for c in checks)
        validation = {"passed": passed, "checks": checks, "draft_hash": self._hash(proposal), "at": _now()}
        return self._save(imp, validation=validation, status="validated" if passed else "failed_validation")

    # ------------------------------------------------------------- approve
    def _versions(self) -> list[dict[str, Any]]:
        out = []
        for d in sorted(self.versions_dir.glob("v*")):
            meta = d / "meta.json"
            if meta.exists():
                out.append(json.loads(meta.read_text(encoding="utf-8")))
        return out

    def versions(self) -> list[dict[str, Any]]:
        return list(reversed(self._versions()))

    def current_version(self) -> int:
        v = self._versions()
        return v[-1]["version"] if v else 0

    def _snapshot(self, reason: str, improvement_id: int | None = None) -> int:
        n = self.current_version() + 1
        d = self.versions_dir / f"v{n:04d}"
        d.mkdir(parents=True)
        shutil.copytree(self.learned_dir, d / "learned")
        if self.regressions_path.exists():
            shutil.copy2(self.regressions_path, d / "kb_regressions.json")
        if self.out_of_scope_path.exists():
            shutil.copy2(self.out_of_scope_path, d / "out_of_scope.json")
        (d / "meta.json").write_text(json.dumps(
            {"version": n, "reason": reason, "improvement_id": improvement_id, "at": _now(),
             "files": sorted(p.name for p in self.learned_dir.glob("*.md"))}, indent=2))
        return n

    def approve(self, improvement_id: int, approver: str) -> dict[str, Any]:
        imp = self.get(improvement_id)
        if imp["status"] != "validated" or not imp["validation"].get("passed"):
            raise ImprovementError("validate the draft successfully before approving")
        if imp["validation"].get("draft_hash") != self._hash(imp["proposal"]):
            raise ImprovementError("the draft changed after validation; validate again")
        if not approver.strip():
            raise ImprovementError("an approver name is required")
        if self.current_version() == 0:
            self._snapshot("baseline before first approved change")
        proposal = imp["proposal"]
        (self.kb_dir / proposal["draft"]["file"]).write_text(
            self._draft_markdown(proposal, approver, improvement_id), encoding="utf-8"
        )
        regressions = self._load_json(self.regressions_path)
        for q in proposal["regression_test"]["queries"]:
            regressions.append({"query": q, "expect_doc": proposal["regression_test"]["expect_doc"],
                                "added_by": f"improvement #{improvement_id}"})
        self.regressions_path.parent.mkdir(parents=True, exist_ok=True)
        self.regressions_path.write_text(json.dumps(regressions, indent=2, ensure_ascii=False), encoding="utf-8")
        # questions that now have an approved answer are no longer "must refuse" checks
        own = {q.lower() for q in proposal["regression_test"]["queries"]}
        refusals = self._load_json(self.out_of_scope_path)
        kept = [r for r in refusals if r["query"].lower() not in own]
        if len(kept) != len(refusals):
            self.out_of_scope_path.write_text(json.dumps(kept, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        version = self._snapshot(f"approved improvement #{improvement_id} ({imp['theme']}) by {approver}", improvement_id)
        return self._save(imp, status="approved", decided_by=approver, kb_version=version)

    def reject(self, improvement_id: int, approver: str) -> dict[str, Any]:
        imp = self.get(improvement_id)
        if imp["status"] in {"approved", "rolled_back"}:
            raise ImprovementError("already applied; use rollback instead")
        return self._save(imp, status="rejected", decided_by=approver)

    # ------------------------------------------------------------ rollback
    def rollback(self, version: int, approver: str) -> dict[str, Any]:
        src = self.versions_dir / f"v{version:04d}"
        if not (src / "meta.json").exists():
            raise ImprovementError(f"version {version} not found")
        for f in self.learned_dir.glob("*.md"):
            f.unlink()
        for f in (src / "learned").glob("*.md"):
            shutil.copy2(f, self.learned_dir / f.name)
        snap_reg = src / "kb_regressions.json"
        if snap_reg.exists():
            shutil.copy2(snap_reg, self.regressions_path)
        snap_oos = src / "out_of_scope.json"
        if snap_oos.exists():
            shutil.copy2(snap_oos, self.out_of_scope_path)
        with self.db.write_lock:
            self.db.connect().execute(
                "UPDATE improvements SET status = 'rolled_back', updated_at = ? WHERE status = 'approved' AND kb_version > ?",
                (_now(), version),
            )
        new_version = self._snapshot(f"rollback to v{version} by {approver}")
        return {"rolled_back_to": version, "new_version": new_version}
