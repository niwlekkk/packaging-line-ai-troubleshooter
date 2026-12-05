import csv
import io
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF
import openpyxl
from docx import Document as DocxDocument
from pptx import Presentation

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
KB_DIR = DATA_DIR / "knowledge_base"
SAMPLE_PPQ_PATH = DATA_DIR / "sample_ppq_spec.md"
LOGS_PATH = DATA_DIR / "maintenance_logs.json"
PENDING_3C_PATH = DATA_DIR / "pending_3c_sync.json"
OPS_TELEMETRY_PATH = DATA_DIR / "ops_telemetry.json"

DEFAULT_3C_PATH = os.getenv(
    "THREE_C_EXCEL_PATH",
    str(DATA_DIR / "hackathon packaging 3c list.xlsx"),
)
THREE_C_SHEET_NAME = "3C Sigmation"
GCS_BUCKET = os.getenv("GCS_BUCKET", "").strip()
GCS_3C_BLOB = os.getenv("GCS_3C_BLOB", "3c/hackathon packaging 3c list.xlsx").strip()
GCS_KB_PREFIX = os.getenv("GCS_KB_PREFIX", "knowledge_base/").strip()
GCS_OPS_BLOB = os.getenv("GCS_OPS_BLOB", "ops/ops_telemetry.json").strip()

TECHNICIAN_ROSTER: dict[str, dict[str, str]] = {
    "OP-101": {"name": "Alex (Operator)", "tier": "L1 Operator", "pin": "1111"},
    "OP-102": {"name": "Mei (Operator)", "tier": "L1 Operator", "pin": "1112"},
    "TC-204": {"name": "Priya (Lead Tech)", "tier": "L2 Technician", "pin": "2222"},
    "EN-309": {"name": "Sam (Process Eng)", "tier": "L3 Engineer", "pin": "3333"},
}

OFF_TOPIC_KEYWORDS = {
    "weather", "recipe", "joke", "poem", "bitcoin", "crypto", "stock",
    "movie", "netflix", "homework", "essay", "horoscope", "lyrics",
    "tiktok", "football", "soccer", "lottery", "dating", "vacation",
}
DOMAIN_KEYWORDS = {
    "box", "tray", "glue", "seal", "tear", "flap", "nozzle", "hose", "tank",
    "pressure", "temp", "temperature", "holding", "conveyor", "jam", "crash",
    "skew", "leak", "string", "ppq", "3c", "line", "sigmation", "f-box",
    "s-box", "sipp", "perforation", "sensor", "robot", "fixed", "pass", "fail",
    "step", "clean", "clog", "loto", "defect", "carton", "dispense", "close",
}

MAX_CALLS_PER_TECH_PER_HOUR = 15
DEFAULT_SHIFT_TOKEN_BUDGET = 150_000

# Validated Sigmation PPQ limits (Table 4: Process Challenge Conditions)
PPQ_LIMITS = {
    "pressure_bar": (3.0, 4.0, "bar"),       # Nominal 3.5 bar +/- 0.5 bar
    "tank_temp_c": (155.0, 165.0, "°C"),     # Nominal 160°C +/- 5°C
    "hose_temp_c": (160.0, 170.0, "°C"),     # Nominal 165°C +/- 5°C
    "nozzle_temp_c": (165.0, 175.0, "°C"),   # Nominal 170°C +/- 5°C
    "holding_time_s": (0.2, 1.5, "s"),       # Validated range 0.2s - 1.5s
}

FIXED_PPQ_PARAMS = {
    "conveyor_speed": 900,
    "nozzle_size_mm": 0.4,
}

STATUS_LABELS = {
    "1": "1 - Raised (no action yet)",
    "2": "2 - Acknowledged / planned",
    "3": "3 - Implemented, pending confirmation",
    "4": "4 - Verified effective (closed)",
}


def _current_wk_code() -> str:
    iso = datetime.now().isocalendar()
    return f"Wk{str(iso.year)[-2:]}{iso.week:02d}"


class PackagingContext:
    """Holds live UI state, persistent knowledge base, and live-synced 3C Excel single source of truth."""

    def __init__(self) -> None:
        KB_DIR.mkdir(parents=True, exist_ok=True)
        self.telemetry: dict[str, float] = {
            "pressure_bar": 3.5,
            "tank_temp_c": 160.0,
            "hose_temp_c": 165.0,
            "nozzle_temp_c": 170.0,
            "holding_time_s": 0.8,
        }
        self.docs_by_name: dict[str, str] = {}
        self.ppq_text: str = ""
        self.ppq_source_name: str = ""
        self.reload_knowledge_base()

        # Single Source of Truth 3C Excel file (local or synced with Google Cloud Storage)
        self.gcs_bucket_name: str = GCS_BUCKET
        self.gcs_3c_blob: str = GCS_3C_BLOB
        self.three_c_path: Path | None = Path(DEFAULT_3C_PATH)
        self.three_c_mtime: float = 0.0
        self.three_c_rows: list[dict[str, str]] = []
        self.three_c_source_name: str = "None loaded"
        if self.gcs_bucket_name:
            self._gcs_pull_knowledge_base()
            self.reload_knowledge_base()
            self._gcs_pull_3c()
            self._gcs_pull_ops()
        if self.three_c_path is not None and self.three_c_path.exists():
            self.reload_3c_from_disk(force=True)
        self.shift_token_budget: int = DEFAULT_SHIFT_TOKEN_BUDGET
        self.active_badge_id: str = "OP-101"
        self.active_incident_id: str | None = None
        self.ops_data: dict[str, Any] = self._load_ops_data()

    # --- Optional Google Cloud Storage Sync (active when GCS_BUCKET env var is set) ---
    def _get_gcs_bucket(self):
        if not self.gcs_bucket_name:
            return None
        from google.cloud import storage

        return storage.Client().bucket(self.gcs_bucket_name)

    def _gcs_pull_3c(self) -> bool:
        bucket = self._get_gcs_bucket()
        if bucket is None or self.three_c_path is None:
            return False
        blob = bucket.blob(self.gcs_3c_blob)
        if blob.exists():
            self.three_c_path.parent.mkdir(parents=True, exist_ok=True)
            blob.download_to_filename(str(self.three_c_path))
            return True
        return False

    def _gcs_push_3c(self) -> None:
        bucket = self._get_gcs_bucket()
        if bucket is None or self.three_c_path is None or not self.three_c_path.exists():
            return
        bucket.blob(self.gcs_3c_blob).upload_from_filename(str(self.three_c_path))

    def _gcs_pull_knowledge_base(self) -> None:
        bucket = self._get_gcs_bucket()
        if bucket is None:
            return
        KB_DIR.mkdir(parents=True, exist_ok=True)
        for blob in bucket.list_blobs(prefix=GCS_KB_PREFIX):
            name = Path(blob.name).name
            if name:
                blob.download_to_filename(str(KB_DIR / name))

    def _gcs_push_kb_file(self, filename: str) -> None:
        bucket = self._get_gcs_bucket()
        if bucket is None:
            return
        local = KB_DIR / Path(filename).name
        if local.exists():
            bucket.blob(f"{GCS_KB_PREFIX}{local.name}").upload_from_filename(str(local))

    def _gcs_delete_kb_file(self, filename: str) -> None:
        bucket = self._get_gcs_bucket()
        if bucket is None:
            return
        blob = bucket.blob(f"{GCS_KB_PREFIX}{Path(filename).name}")
        if blob.exists():
            blob.delete()

    def _gcs_pull_ops(self) -> None:
        bucket = self._get_gcs_bucket()
        if bucket is None:
            return
        blob = bucket.blob(GCS_OPS_BLOB)
        if blob.exists():
            OPS_TELEMETRY_PATH.parent.mkdir(parents=True, exist_ok=True)
            blob.download_to_filename(str(OPS_TELEMETRY_PATH))

    def _gcs_push_ops(self) -> None:
        bucket = self._get_gcs_bucket()
        if bucket is None or not OPS_TELEMETRY_PATH.exists():
            return
        bucket.blob(GCS_OPS_BLOB).upload_from_filename(str(OPS_TELEMETRY_PATH))

    # --- Operations, Guardrails & Token Tracking ---
    @staticmethod
    def _load_ops_data() -> dict[str, Any]:
        if OPS_TELEMETRY_PATH.exists():
            try:
                return json.loads(OPS_TELEMETRY_PATH.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"incidents": [], "events": []}

    def _save_ops_data(self) -> None:
        OPS_TELEMETRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        OPS_TELEMETRY_PATH.write_text(json.dumps(self.ops_data, indent=2), encoding="utf-8")
        self._gcs_push_ops()

    def total_shift_tokens(self) -> int:
        return sum(int(e.get("tokens", 0)) for e in self.ops_data.get("events", []))

    def record_ops_event(
        self,
        badge_id: str,
        event_type: str,
        model: str = "none",
        tokens: int = 0,
        incident_id: str | None = None,
        note: str = "",
    ) -> None:
        tech = TECHNICIAN_ROSTER.get(badge_id, {"name": badge_id, "tier": "L1 Operator"})
        self.ops_data.setdefault("events", []).append(
            {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "badge_id": badge_id,
                "tech_name": tech["name"],
                "tier": tech["tier"],
                "event_type": event_type,
                "model": model,
                "tokens": int(tokens),
                "incident_id": incident_id or self.active_incident_id or "",
                "note": note[:160],
            }
        )
        self._save_ops_data()

    def check_guardrails(self, badge_id: str, text: str, has_image: bool) -> tuple[bool, str]:
        """0-token shop-floor guardrail against frivolous prompts, spam, and budget overrun."""
        clean = (text or "").strip()
        if not clean and not has_image:
            return False, "Please select a symptom, describe the packaging issue, or attach a defect photo."

        if len(clean) < 3 and not has_image:
            self.record_ops_event(badge_id, "blocked_frivolous", note=f"Too short: {clean}")
            return False, "Blocked (0 tokens spent): Message is too short to diagnose."

        words = {w.strip(".,!?()[]{}:;\"'").lower() for w in clean.split()}
        if not has_image:
            if words & OFF_TOPIC_KEYWORDS and not (words & DOMAIN_KEYWORDS):
                self.record_ops_event(badge_id, "blocked_frivolous", note=f"Off-topic: {clean}")
                return (
                    False,
                    "Blocked by Shop-Floor Guardrail (0 tokens spent): Only Sigmation packaging, equipment, PPQ, and 3C queries are permitted.",
                )

        # Hourly per-technician rate limit
        now = datetime.now()
        recent_calls = 0
        for ev in self.ops_data.get("events", []):
            if ev.get("badge_id") == badge_id and ev.get("event_type") == "ai_call":
                try:
                    dt = datetime.fromisoformat(ev["timestamp"])
                    if (now - dt).total_seconds() <= 3600:
                        recent_calls += 1
                except Exception:
                    pass
        if recent_calls >= MAX_CALLS_PER_TECH_PER_HOUR:
            self.record_ops_event(badge_id, "rate_limited", note="Hourly call cap reached")
            return (
                False,
                f"Rate limit reached ({MAX_CALLS_PER_TECH_PER_HOUR} AI calls/hour for {badge_id}). Escalate to Lead Tech or use Tier-0 check.",
            )

        if self.total_shift_tokens() >= self.shift_token_budget:
            return (
                False,
                f"Shift token budget ({self.shift_token_budget:,} tokens) reached. Manager override required in Operations tab.",
            )

        return True, "OK"

    def run_tier0_check(self, symptom_hint: str = "") -> dict[str, Any]:
        """Zero-token deterministic check against Sigmation PPQ limits and Status-4 3C history."""
        anomalies = []
        quick_fixes = []
        targets = {
            "pressure_bar": (3.5, "Adjust pneumatic regulator back to 3.5 bar (PPQ: 3.0–4.0 bar)."),
            "tank_temp_c": (160.0, "Set glue tank temperature back to 160°C (PPQ: 155–165°C)."),
            "hose_temp_c": (165.0, "Set heated hose temperature back to 165°C (PPQ: 160–170°C)."),
            "nozzle_temp_c": (170.0, "Set nozzle temperature back to 170°C (PPQ: 165–175°C)."),
            "holding_time_s": (0.8, "Adjust flap compression holding time into 0.2–1.5 s window (nominal 0.8 s)."),
        }
        for key, (low, high, unit) in PPQ_LIMITS.items():
            val = self.telemetry.get(key, (low + high) / 2)
            if not (low <= val <= high):
                direction = "LOW" if val < low else "HIGH"
                anomalies.append(f"{key} is {direction}: {val} {unit} (PPQ: {low}–{high} {unit})")
                quick_fixes.append(targets[key][1])

        verified_matches = []
        if symptom_hint.strip() and self.three_c_rows:
            kws = [k.lower() for k in symptom_hint.split() if len(k) > 2]
            for r in self.three_c_rows:
                if r.get("Status") == "4":
                    blob = f"{r.get('Part', '')} {r.get('Concern', '')} {r.get('Cause', '')}".lower()
                    if any(k in blob for k in kws):
                        verified_matches.append(
                            {
                                "Part": r.get("Part", ""),
                                "Concern": r.get("Concern", ""),
                                "Verified Cause": r.get("Cause", ""),
                                "Proven Countermeasure": r.get("Countermeasure", ""),
                            }
                        )
                        if len(verified_matches) >= 3:
                            break

        return {
            "tokens_used": 0,
            "anomalies": anomalies,
            "quick_fixes": quick_fixes,
            "verified_3c_matches": verified_matches,
        }

    def ensure_active_incident(self, badge_id: str, part: str, concern: str, row_3c: int | None = None) -> str:
        tech = TECHNICIAN_ROSTER.get(badge_id, {"name": badge_id, "tier": "L1 Operator"})
        if self.active_incident_id:
            for inc in self.ops_data.get("incidents", []):
                if inc["incident_id"] == self.active_incident_id and inc["status"] != "4":
                    if row_3c and not inc.get("row_3c"):
                        inc["row_3c"] = row_3c
                    self._save_ops_data()
                    return self.active_incident_id

        inc_id = f"INC-{len(self.ops_data.get('incidents', [])) + 1:03d}"
        self.active_incident_id = inc_id
        self.ops_data.setdefault("incidents", []).append(
            {
                "incident_id": inc_id,
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "row_3c": row_3c or 0,
                "part": part,
                "concern": concern[:120],
                "raised_by_badge": badge_id,
                "raised_by_name": tech["name"],
                "raised_by_tier": tech["tier"],
                "closed_by_badge": "",
                "closed_by_name": "",
                "status": "3",
                "ai_turns": 0,
                "retry_count": 0,
                "escalated": False,
                "first_time_fix": False,
                "prompt_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "models_used": [],
            }
        )
        self._save_ops_data()
        return inc_id

    def attach_tokens_to_incident(
        self,
        badge_id: str,
        model: str,
        prompt_tokens: int,
        output_tokens: int,
        total_tokens: int,
        is_retry: bool = False,
        escalated: bool = False,
    ) -> None:
        inc_id = self.ensure_active_incident(badge_id, "Packaging Line", "Active troubleshooting session")
        for inc in self.ops_data.get("incidents", []):
            if inc["incident_id"] == inc_id:
                inc["ai_turns"] = int(inc.get("ai_turns", 0)) + 1
                if is_retry:
                    inc["retry_count"] = int(inc.get("retry_count", 0)) + 1
                if escalated:
                    inc["escalated"] = True
                inc["prompt_tokens"] = int(inc.get("prompt_tokens", 0)) + int(prompt_tokens)
                inc["output_tokens"] = int(inc.get("output_tokens", 0)) + int(output_tokens)
                inc["total_tokens"] = int(inc.get("total_tokens", 0)) + int(total_tokens)
                if model not in inc.get("models_used", []):
                    inc.setdefault("models_used", []).append(model)
                break
        self.record_ops_event(
            badge_id=badge_id,
            event_type="ai_call",
            model=model,
            tokens=total_tokens,
            incident_id=inc_id,
            note="Retry step" if is_retry else "Diagnosis / follow-up",
        )
        if escalated:
            self.record_ops_event(badge_id, "escalation", model=model, tokens=0, incident_id=inc_id, note="Escalated to L2/L3")

    def mark_incident_closed(self, badge_id: str, row_3c: int | None = None) -> None:
        tech = TECHNICIAN_ROSTER.get(badge_id, {"name": badge_id, "tier": "L1 Operator"})
        target = None
        for inc in reversed(self.ops_data.get("incidents", [])):
            if (row_3c and inc.get("row_3c") == row_3c) or (inc["incident_id"] == self.active_incident_id):
                target = inc
                break
        if target is not None:
            target["status"] = "4"
            target["closed_by_badge"] = badge_id
            target["closed_by_name"] = tech["name"]
            target["first_time_fix"] = int(target.get("retry_count", 0)) == 0 and not target.get("escalated", False)
            self._save_ops_data()
        self.record_ops_event(badge_id, "closed_fix", incident_id=target["incident_id"] if target else "", note=f"Closed row {row_3c or ''}")
        self.active_incident_id = None

    # --- Persistent Background Knowledge Repository ---
    @staticmethod
    def _extract_document_text(filename: str, raw_bytes: bytes) -> str:
        """Extract text (and nested tables) from PDF, Word (.docx), PowerPoint (.pptx), MD, or TXT."""
        lower = filename.lower()
        if lower.endswith(".pdf"):
            with fitz.open(stream=raw_bytes, filetype="pdf") as doc:
                pages = [f"--- Page {i + 1} ---\n{page.get_text()}" for i, page in enumerate(doc)]
            return "\n\n".join(pages)

        if lower.endswith(".docx"):
            doc = DocxDocument(io.BytesIO(raw_bytes))
            parts: list[str] = []
            for p in doc.paragraphs:
                if p.text.strip():
                    parts.append(p.text.strip())

            def _extract_table(table, label: str) -> None:
                rows_text = []
                for row in table.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    if any(cells):
                        rows_text.append(" | ".join(cells))
                    for c in row.cells:
                        for nt_idx, nt in enumerate(c.tables, start=1):
                            _extract_table(nt, f"{label} Nested {nt_idx}")
                if rows_text:
                    parts.append(f"--- {label} ---\n" + "\n".join(rows_text))

            for t_idx, table in enumerate(doc.tables, start=1):
                _extract_table(table, f"Table {t_idx}")
            return "\n\n".join(parts)

        if lower.endswith(".pptx"):
            prs = Presentation(io.BytesIO(raw_bytes))
            slides_text: list[str] = []
            for s_idx, slide in enumerate(prs.slides, start=1):
                items: list[str] = []
                for shape in slide.shapes:
                    if shape.has_text_frame and shape.text_frame.text.strip():
                        items.append(shape.text_frame.text.strip())
                    if shape.has_table:
                        for row in shape.table.rows:
                            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                            if any(cells):
                                items.append(" | ".join(cells))
                if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                    notes = slide.notes_slide.notes_text_frame.text.strip()
                    if notes:
                        items.append(f"[Speaker Notes]: {notes}")
                if items:
                    slides_text.append(f"--- Slide {s_idx} ---\n" + "\n".join(items))
            return "\n\n".join(slides_text)

        return raw_bytes.decode("utf-8", errors="replace")

    def reload_knowledge_base(self) -> str:
        """Auto-load all saved background documents from data/knowledge_base/."""
        KB_DIR.mkdir(parents=True, exist_ok=True)
        self.docs_by_name = {}
        allowed = {".pdf", ".docx", ".pptx", ".md", ".txt"}
        for f in sorted(KB_DIR.iterdir()):
            if f.is_file() and f.suffix.lower() in allowed:
                try:
                    self.docs_by_name[f.name] = self._extract_document_text(f.name, f.read_bytes())
                except Exception as exc:
                    self.docs_by_name[f.name] = f"(Failed to parse {f.name}: {exc})"
        self._rebuild_combined_docs()
        return f"Loaded {len(self.docs_by_name)} document(s) from knowledge_base."

    def save_background_documents(self, files: list[tuple[str, bytes]]) -> str:
        """Persist uploaded Office/PDF/text files into data/knowledge_base/ and reload."""
        KB_DIR.mkdir(parents=True, exist_ok=True)
        for filename, raw_bytes in files:
            safe_name = Path(filename).name
            (KB_DIR / safe_name).write_bytes(raw_bytes)
            self._gcs_push_kb_file(safe_name)
        return self.reload_knowledge_base()

    def remove_knowledge_doc(self, filename: str) -> None:
        target = KB_DIR / Path(filename).name
        if target.exists():
            target.unlink()
        self._gcs_delete_kb_file(filename)
        self.reload_knowledge_base()

    def _rebuild_combined_docs(self) -> None:
        if not self.docs_by_name:
            self.ppq_text = SAMPLE_PPQ_PATH.read_text(encoding="utf-8")
            self.ppq_source_name = "sample_ppq_spec.md (Default)"
            return
        sections = [f"=== Document: {name} ===\n{txt}" for name, txt in self.docs_by_name.items()]
        self.ppq_text = "\n\n".join(sections)
        self.ppq_source_name = ", ".join(self.docs_by_name.keys())

    # --- Single Source of Truth: 3C Excel Sync ---
    def set_3c_path(self, path_str: str) -> str:
        p = Path(path_str.strip().strip('"'))
        if not p.exists():
            return f"File not found: {p}"
        self.three_c_path = p
        return self.reload_3c_from_disk(force=True)

    def reload_3c_from_disk(self, force: bool = False) -> str:
        """Re-read the 3C Excel file (pulling from GCS first if configured)."""
        if self.gcs_bucket_name:
            self._gcs_pull_3c()
            force = True
        if self.three_c_path is None or not self.three_c_path.exists():
            return "No 3C Excel file configured."
        mtime = self.three_c_path.stat().st_mtime
        if not force and mtime == self.three_c_mtime:
            return f"3C up to date ({len(self.three_c_rows)} records)."

        raw = self.three_c_path.read_bytes()
        msg = self.load_3c_bytes(self.three_c_path.name, raw)
        self.three_c_mtime = mtime
        return msg

    def load_3c_bytes(self, filename: str, raw_bytes: bytes) -> str:
        """Parse the 3C Sigmation sheet (or generic Excel/CSV) into structured records."""
        rows: list[dict[str, str]] = []
        lower = filename.lower()

        if lower.endswith(".csv"):
            text = raw_bytes.decode("utf-8", errors="replace")
            for r in csv.DictReader(io.StringIO(text)):
                cleaned = {str(k).strip(): str(v).strip() for k, v in r.items() if k and v is not None and str(v).strip()}
                if cleaned:
                    rows.append(cleaned)
        else:
            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
            try:
                if THREE_C_SHEET_NAME in wb.sheetnames:
                    ws = wb[THREE_C_SHEET_NAME]
                    # Sigmation 3C sheet has headers on rows 4 & 5, data from row 6 onward
                    for row_idx, r in enumerate(ws.iter_rows(min_row=6, max_col=17, values_only=True), start=6):
                        def _val(idx: int) -> str:
                            v = r[idx] if idx < len(r) else None
                            if v is None:
                                return ""
                            s = str(v).strip()
                            return "" if s in ("#VALUE!", "None") else s

                        concern = _val(4)
                        cause = _val(7)
                        countermeasure = _val(9)
                        if not (concern or cause or countermeasure):
                            continue
                        status_raw = _val(16)
                        rows.append(
                            {
                                "Row": str(row_idx),
                                "No": _val(0),
                                "Category": _val(1),
                                "Model": _val(2),
                                "Part": _val(3),
                                "Concern": concern,
                                "Total Qty": _val(5),
                                "Cause": cause,
                                "Countermeasure": countermeasure,
                                "Raise By": _val(11),
                                "Severity": _val(12),
                                "Action by": _val(13),
                                "Weekday raised": _val(14),
                                "Weekday closed": _val(15),
                                "Status": status_raw,
                                "Status Label": STATUS_LABELS.get(status_raw, status_raw or "Unspecified"),
                            }
                        )
                else:
                    for sheet_name in wb.sheetnames:
                        ws = wb[sheet_name]
                        sheet_rows = list(ws.iter_rows(values_only=True))
                        header_idx = next(
                            (i for i, r in enumerate(sheet_rows) if any(c is not None and str(c).strip() for c in r)),
                            None,
                        )
                        if header_idx is None:
                            continue
                        headers = [
                            str(c).strip() if c is not None and str(c).strip() else f"Col_{j + 1}"
                            for j, c in enumerate(sheet_rows[header_idx])
                        ]
                        for r in sheet_rows[header_idx + 1 :]:
                            if not any(c is not None and str(c).strip() for c in r):
                                continue
                            record = {"_sheet": sheet_name}
                            for h, cell in zip(headers, r):
                                if cell is not None and str(cell).strip():
                                    record[h] = str(cell).strip()
                            if len(record) > 1:
                                rows.append(record)
            finally:
                wb.close()

        self.three_c_rows = rows
        self.three_c_source_name = filename
        return f"Loaded 3C '{filename}' ({len(rows)} records)."

    def append_3c_entry(
        self,
        category: str,
        part: str,
        concern: str,
        cause: str,
        countermeasure: str,
        raise_by: str = "AI Agent / Production",
        action_by: str = "On-Shift Tech",
        status: str = "3",
    ) -> dict[str, Any]:
        """Append a new 3C row directly into the '3C Sigmation' sheet of the shared Excel file."""
        wk = _current_wk_code()
        entry_payload = {
            "Category": category,
            "Part": part,
            "Concern": concern,
            "Cause": cause,
            "Countermeasure": countermeasure,
            "Raise By": raise_by,
            "Action by": action_by,
            "Weekday raised": wk,
            "Weekday closed": wk if str(status) == "4" else "",
            "Status": str(status),
        }

        if self.three_c_path is None or not self.three_c_path.exists():
            self._queue_pending_3c(entry_payload)
            return {
                "status": "queued_no_file",
                "message": "No 3C Excel file path configured; saved to pending_3c_sync.json.",
                "entry": entry_payload,
            }

        try:
            wb = openpyxl.load_workbook(self.three_c_path)
            if THREE_C_SHEET_NAME not in wb.sheetnames:
                wb.close()
                self._queue_pending_3c(entry_payload)
                return {
                    "status": "queued_missing_sheet",
                    "message": f"Sheet '{THREE_C_SHEET_NAME}' not found in workbook; saved to pending queue.",
                    "entry": entry_payload,
                }

            ws = wb[THREE_C_SHEET_NAME]
            # Find next empty row starting from row 6 (check Concern col 5 & Cause col 8)
            next_row = 6
            for r in range(6, ws.max_row + 2):
                if ws.cell(r, 5).value is None and ws.cell(r, 8).value is None and ws.cell(r, 10).value is None:
                    next_row = r
                    break

            ws.cell(next_row, 2).value = category
            ws.cell(next_row, 4).value = part
            ws.cell(next_row, 5).value = concern
            ws.cell(next_row, 8).value = cause
            ws.cell(next_row, 10).value = countermeasure
            ws.cell(next_row, 12).value = raise_by
            ws.cell(next_row, 14).value = action_by
            ws.cell(next_row, 15).value = wk
            if str(status) == "4":
                ws.cell(next_row, 16).value = wk
            ws.cell(next_row, 17).value = int(status) if str(status).isdigit() else status

            wb.save(self.three_c_path)
            wb.close()
            self._gcs_push_3c()
            self.reload_3c_from_disk(force=True)
            return {
                "status": "written_to_3c_excel",
                "file": f"gs://{self.gcs_bucket_name}/{self.gcs_3c_blob}" if self.gcs_bucket_name else str(self.three_c_path),
                "sheet": THREE_C_SHEET_NAME,
                "row": next_row,
                "entry": entry_payload,
            }
        except PermissionError:
            self._queue_pending_3c(entry_payload)
            return {
                "status": "locked_in_excel",
                "message": (
                    "The 3C Excel file is currently open in Microsoft Excel. "
                    "Saved to pending queue — close Excel and click 'Sync Pending to 3C' in the sidebar."
                ),
                "entry": entry_payload,
            }

    def update_3c_row(
        self,
        row_number: int,
        closed_by: str,
        status: str = "4",
        updated_cause: str = "",
        updated_countermeasure: str = "",
    ) -> dict[str, Any]:
        """Update an existing row in '3C Sigmation' (e.g., record who closed it and set Status 4)."""
        if self.three_c_path is None or not self.three_c_path.exists():
            return {"status": "error", "message": "No 3C Excel file configured."}
        wk = _current_wk_code()
        try:
            wb = openpyxl.load_workbook(self.three_c_path)
            if THREE_C_SHEET_NAME not in wb.sheetnames:
                wb.close()
                return {"status": "error", "message": f"Sheet '{THREE_C_SHEET_NAME}' not found."}
            ws = wb[THREE_C_SHEET_NAME]
            if updated_cause:
                ws.cell(row_number, 8).value = updated_cause
            if updated_countermeasure:
                ws.cell(row_number, 10).value = updated_countermeasure
            if closed_by:
                ws.cell(row_number, 14).value = closed_by
            if str(status) == "4":
                ws.cell(row_number, 16).value = wk
            ws.cell(row_number, 17).value = int(status) if str(status).isdigit() else status
            wb.save(self.three_c_path)
            wb.close()
            self._gcs_push_3c()
            self.reload_3c_from_disk(force=True)
            return {
                "status": "updated_in_3c_excel",
                "row": row_number,
                "closed_by": closed_by,
                "weekday_closed": wk if str(status) == "4" else "",
                "new_status": str(status),
            }
        except PermissionError:
            return {
                "status": "locked_in_excel",
                "message": "The 3C Excel file is currently open in Microsoft Excel. Please close Excel and retry.",
            }

    @staticmethod
    def _queue_pending_3c(entry: dict[str, Any]) -> None:
        pending = []
        if PENDING_3C_PATH.exists():
            pending = json.loads(PENDING_3C_PATH.read_text(encoding="utf-8"))
        pending.append(entry)
        PENDING_3C_PATH.write_text(json.dumps(pending, indent=2), encoding="utf-8")

    def sync_pending_3c(self) -> str:
        """Flush any queued 3C entries into the Excel file once Excel is closed."""
        if not PENDING_3C_PATH.exists():
            return "No pending 3C entries."
        pending = json.loads(PENDING_3C_PATH.read_text(encoding="utf-8"))
        if not pending:
            return "No pending 3C entries."
        remaining = []
        synced = 0
        for item in pending:
            res = self.append_3c_entry(
                category=item.get("Category", "Equipment"),
                part=item.get("Part", "F-box"),
                concern=item.get("Concern", ""),
                cause=item.get("Cause", ""),
                countermeasure=item.get("Countermeasure", ""),
                raise_by=item.get("Raise By", "AI Agent / Production"),
                action_by=item.get("Action by", "On-Shift Tech"),
                status=item.get("Status", "3"),
            )
            if res["status"] == "written_to_3c_excel":
                synced += 1
            else:
                remaining.append(item)
        PENDING_3C_PATH.write_text(json.dumps(remaining, indent=2), encoding="utf-8")
        return f"Synced {synced} entry(s) to 3C Excel. Remaining pending: {len(remaining)}."


def build_agent_tools(ctx: PackagingContext, call_log: list[dict[str, Any]]):
    """Create bound tool functions so Gemini can inspect state, read live 3C, and populate new 3C rows."""

    def _record(name: str, args: dict[str, Any], result: Any) -> Any:
        call_log.append({"tool": name, "args": args, "result": result})
        return result

    def get_ppq_specifications(query: str = "all") -> dict[str, Any]:
        """Return a token-lean excerpt of the loaded PPQ report / background Office & PDF documents.

        Args:
            query: Keyword or section to focus on (e.g. 'glue', 'holding time', 'tear').
        """
        text = ctx.ppq_text
        if query and query.lower() != "all" and len(text) > 4000:
            keywords = [k.strip().lower() for k in query.split() if k.strip()]
            chunks = text.split("\n\n")
            matched = [c for c in chunks if any(k in c.lower() for k in keywords)]
            excerpt = "\n\n".join(matched[:6])[:4500] if matched else text[:4000]
        else:
            excerpt = text[:4500]

        return _record(
            "get_ppq_specifications",
            {"query": query},
            {"source": ctx.ppq_source_name, "content": excerpt},
        )

    def get_machine_telemetry() -> dict[str, Any]:
        """Read current Sigmation packaging machine telemetry and compare against PPQ limits."""
        readings = {}
        anomalies = []
        for key, (low, high, unit) in PPQ_LIMITS.items():
            value = ctx.telemetry.get(key, (low + high) / 2)
            in_spec = low <= value <= high
            readings[key] = {
                "value": value,
                "unit": unit,
                "ppq_range": f"{low} - {high} {unit}",
                "status": "IN_SPEC" if in_spec else "OUT_OF_SPEC",
            }
            if not in_spec:
                direction = "LOW" if value < low else "HIGH"
                anomalies.append(f"{key} is {direction} ({value} {unit}, spec {low}-{high} {unit})")

        return _record(
            "get_machine_telemetry",
            {},
            {
                "readings": readings,
                "fixed_parameters": FIXED_PPQ_PARAMS,
                "anomalies": anomalies,
            },
        )

    def get_recent_maintenance_logs(limit: int = 5) -> dict[str, Any]:
        """Fetch recent shift handover logs for this packaging line.

        Args:
            limit: Maximum number of recent entries to return.
        """
        if not LOGS_PATH.exists():
            logs = []
        else:
            logs = json.loads(LOGS_PATH.read_text(encoding="utf-8"))
        return _record(
            "get_recent_maintenance_logs",
            {"limit": limit},
            {"logs": logs[-limit:]},
        )

    def search_3c_history(query: str = "all", limit: int = 5) -> dict[str, Any]:
        """Search the live-synced 3C (Concern, Cause, Countermeasure) Excel single source of truth.
        Automatically reloads from disk to pick up manual engineer updates and prioritizes Status 4 (verified) fixes.

        Args:
            query: Keywords describing the defect, part (e.g. 'Insert Tray', 'F-box'), or symptom.
            limit: Maximum number of matching 3C records to return.
        """
        ctx.reload_3c_from_disk(force=False)
        if not ctx.three_c_rows:
            return _record(
                "search_3c_history",
                {"query": query, "limit": limit},
                {"status": "no_3c_report_loaded", "matches": []},
            )

        keywords = [k.strip().lower() for k in query.split() if k.strip()] if query and query.lower() != "all" else []
        if not keywords:
            matches = ctx.three_c_rows[:limit]
        else:
            scored = []
            for row in ctx.three_c_rows:
                blob = " ".join(row.values()).lower()
                kw_score = sum(1 for k in keywords if k in blob)
                if kw_score > 0:
                    # Boost Status 4 (verified effective) records so proven learnings rank higher
                    verified_bonus = 2 if row.get("Status") == "4" else 0
                    scored.append((kw_score + verified_bonus, row))
            scored.sort(key=lambda x: x[0], reverse=True)
            matches = [row for _, row in scored[:limit]]

        return _record(
            "search_3c_history",
            {"query": query, "limit": limit},
            {
                "source": ctx.three_c_source_name,
                "total_records": len(ctx.three_c_rows),
                "matched_count": len(matches),
                "matches": matches,
            },
        )

    def add_3c_learning(
        concern: str,
        cause: str,
        countermeasure: str,
        raise_by: str = "On-Shift Tech",
        part: str = "F-box",
        category: str = "Equipment",
        action_by: str = "",
        status: str = "3",
    ) -> dict[str, Any]:
        """Populate a new row in the shared '3C Sigmation' Excel list and save to shift logs.
        Use status='3' (Implementation, pending engineer confirmation) by default, or status='4' if explicitly verified effective.

        Args:
            concern: Concise description of the packaging defect/concern.
            cause: Identified root cause (include out-of-spec telemetry if relevant).
            countermeasure: Corrective action taken or recommended.
            raise_by: Exact name of the technician who raised the issue (e.g. from WhatsApp sender).
            part: Packaging part affected (e.g. 'F-box', 'Insert Tray', 'Accessory Box', 'SIPP Box').
            category: Category such as 'Equipment', 'Process', or 'Incoming'.
            action_by: Exact name of the technician/engineer who applied or closed the fix (leave empty if not yet closed).
            status: '3' for pending engineer confirmation, '4' for verified effective.
        """
        res_3c = ctx.append_3c_entry(
            category=category,
            part=part,
            concern=concern,
            cause=cause,
            countermeasure=countermeasure,
            raise_by=raise_by,
            action_by=action_by,
            status=status,
        )
        ctx.ensure_active_incident(
            badge_id=ctx.active_badge_id,
            part=part,
            concern=concern,
            row_3c=res_3c.get("row"),
        )
        if str(status) == "4":
            ctx.mark_incident_closed(ctx.active_badge_id, row_3c=res_3c.get("row"))

        # Also mirror in local shift log
        logs = json.loads(LOGS_PATH.read_text(encoding="utf-8")) if LOGS_PATH.exists() else []
        logs.append(
            {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "raise_by": raise_by,
                "action_by": action_by,
                "part": part,
                "defect_type": concern,
                "root_cause": cause,
                "action_taken": countermeasure,
                "3c_status": status,
            }
        )
        LOGS_PATH.write_text(json.dumps(logs, indent=2), encoding="utf-8")

        return _record(
            "add_3c_learning",
            {
                "category": category,
                "part": part,
                "concern": concern,
                "cause": cause,
                "countermeasure": countermeasure,
                "raise_by": raise_by,
                "action_by": action_by,
                "status": status,
            },
            res_3c,
        )

    def update_3c_status(
        row_number: int,
        closed_by: str,
        status: str = "4",
        updated_cause: str = "",
        updated_countermeasure: str = "",
    ) -> dict[str, Any]:
        """Update an existing 3C row when a technician/engineer confirms or closes a fix.
        Preserves who originally raised the issue and records who closed it ('Action by') and 'Weekday closed'.

        Args:
            row_number: The Excel row number returned when the 3C entry was logged.
            closed_by: Exact name of the technician/engineer who closed/confirmed the fix (from WhatsApp sender).
            status: New status ('4' for verified effective/closed, '3' for pending confirmation).
            updated_cause: Optional refined root cause if new details were found.
            updated_countermeasure: Optional refined countermeasure that actually resolved the issue.
        """
        res = ctx.update_3c_row(
            row_number=row_number,
            closed_by=closed_by,
            status=status,
            updated_cause=updated_cause,
            updated_countermeasure=updated_countermeasure,
        )
        if str(status) == "4":
            ctx.mark_incident_closed(ctx.active_badge_id, row_3c=row_number)
        return _record(
            "update_3c_status",
            {
                "row_number": row_number,
                "closed_by": closed_by,
                "status": status,
                "updated_cause": updated_cause,
                "updated_countermeasure": updated_countermeasure,
            },
            res,
        )

    return [
        get_ppq_specifications,
        get_machine_telemetry,
        get_recent_maintenance_logs,
        search_3c_history,
        add_3c_learning,
        update_3c_status,
    ]
