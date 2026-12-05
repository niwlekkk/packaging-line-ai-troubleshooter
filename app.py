import base64
import html
import io
import json
import os
import re
from datetime import datetime

import streamlit as st
from dotenv import load_dotenv
from PIL import Image

from agent import PackagingAgent
from tools import (
    DEFAULT_3C_PATH,
    FIXED_PPQ_PARAMS,
    PENDING_3C_PATH,
    PPQ_LIMITS,
    TECHNICIAN_ROSTER,
    PackagingContext,
)

load_dotenv()

st.set_page_config(
    page_title="Sigmation Packaging Line AI",
    page_icon="📦",
    layout="wide",
)

SCENARIOS = {
    "Custom / Manual": None,
    "Scenario 1: Weak Fiber Tear (<80%)": {
        "pressure_bar": 2.7,
        "tank_temp_c": 150.0,
        "hose_temp_c": 156.0,
        "nozzle_temp_c": 161.0,
        "holding_time_s": 0.1,
    },
    "Scenario 2: Glue Leakage / Stringing": {
        "pressure_bar": 4.4,
        "tank_temp_c": 164.0,
        "hose_temp_c": 174.0,
        "nozzle_temp_c": 181.0,
        "holding_time_s": 0.8,
    },
    "Scenario 3: Incomplete Glue Dispense": {
        "pressure_bar": 2.6,
        "tank_temp_c": 159.0,
        "hose_temp_c": 164.0,
        "nozzle_temp_c": 169.0,
        "holding_time_s": 0.8,
    },
}

SENDER_COLORS = {
    "Alex": "#128C7E",
    "Mei": "#D97706",
    "Priya": "#7C3AED",
    "Sam": "#2563EB",
}


def init_state() -> None:
    if "ctx" not in st.session_state:
        st.session_state.ctx = PackagingContext()
    if "wa_messages" not in st.session_state:
        st.session_state.wa_messages = [
            {
                "sender": "Line-A AI Bot",
                "is_bot": True,
                "time": datetime.now().strftime("%H:%M"),
                "text": (
                    "👋 **Sigmation Line-A Bot** online.\n"
                    "Select a **Part + Symptom** on the right (or attach a photo) and tap:\n"
                    "• `⚡ !check` for an instant **0-token** PPQ & 3C check\n"
                    "• `🔍 !fix` for full AI visual/root-cause diagnosis & auto-3C logging"
                ),
            }
        ]
    if "agent" not in st.session_state:
        st.session_state.agent = None
    if "agent_key_model" not in st.session_state:
        st.session_state.agent_key_model = None
    if "last_scenario" not in st.session_state:
        st.session_state.last_scenario = "Custom / Manual"


def get_agent(api_key: str, model: str, smart_routing: bool) -> PackagingAgent:
    key_model = (api_key, model, smart_routing)
    if st.session_state.agent is None or st.session_state.agent_key_model != key_model:
        st.session_state.agent = PackagingAgent(
            api_key,
            model,
            st.session_state.ctx,
            smart_routing=smart_routing,
        )
        st.session_state.agent_key_model = key_model
    return st.session_state.agent


def _pil_to_data_uri(img: Image.Image) -> str:
    thumb = img.copy()
    thumb.thumbnail((420, 420), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    thumb.convert("RGB").save(buf, format="JPEG", quality=82)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _wa_format_text(raw: str) -> str:
    safe = html.escape(raw)
    safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
    safe = re.sub(
        r"`([^`]+)`",
        r"<code style='background:#f0f2f5;padding:1px 4px;border-radius:4px;font-size:12px;'>\1</code>",
        safe,
    )
    safe = re.sub(
        r"(@(?:Priya \(Lead Tech\)|Sam \(Process Eng\)|Priya|Sam))",
        r"<span style='color:#027EB5;font-weight:700;'>\1</span>",
        safe,
    )
    return safe.replace("\n", "<br>")


init_state()
ctx: PackagingContext = st.session_state.ctx

# --- Compact Sidebar: Model Optimizer, Demo Preset & Reset ---
with st.sidebar:
    st.header("⚡ AI & Token Optimizer")
    api_key = st.text_input(
        "Gemini API Key",
        value=os.getenv("GEMINI_API_KEY", ""),
        type="password",
    )
    model_name = st.selectbox(
        "Primary Diagnosis Model",
        options=[
            "gemini-4-neon",
            "gemini-4-hydrogen",
            "gemini-4-carbon",
            "gemini-4-argon",
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
        ],
        index=0,
    )
    smart_routing = st.checkbox(
        "Smart Routing (`flash-lite` for follow-ups/closures)",
        value=True,
    )
    used_tokens = ctx.total_shift_tokens()
    budget_pct = min(1.0, used_tokens / max(1, ctx.shift_token_budget))
    st.progress(budget_pct, text=f"Shift Tokens: {used_tokens:,} / {ctx.shift_token_budget:,}")

    st.divider()
    st.header("🎬 Demo Machine Preset")
    selected_scenario = st.selectbox(
        "Simulate machine state",
        list(SCENARIOS.keys()),
        help="Quickly simulate out-of-spec telemetry (fine-tune sliders in Tab 2).",
    )
    if selected_scenario != st.session_state.last_scenario:
        st.session_state.last_scenario = selected_scenario
        if SCENARIOS[selected_scenario] is not None:
            for k, v in SCENARIOS[selected_scenario].items():
                ctx.telemetry[k] = v

    st.divider()
    st.caption(
        f"📄 Docs loaded: `{ctx.ppq_source_name}`\n\n"
        f"📊 3C rows: **{len(ctx.three_c_rows)}** "
        f"(**{sum(1 for r in ctx.three_c_rows if r.get('Status') == '4')}** Status 4)"
    )
    if st.button("🔄 Reset WhatsApp Chat", use_container_width=True):
        st.session_state.wa_messages = [st.session_state.wa_messages[0]]
        if st.session_state.agent is not None:
            st.session_state.agent.reset_context()
        ctx.active_incident_id = None
        st.rerun()

# --- Main Header ---
st.title("📦 Sigmation Packaging Line — AI Operations Hub")
st.caption(
    "**Technicians** troubleshoot exclusively via **WhatsApp** (Tab 1) • "
    "**Engineers & Managers** manage telemetry, knowledge uploads, 3C Single Source of Truth, and token KPIs (Tabs 2–4)."
)

tab_whatsapp, tab_eng, tab_3c, tab_manager = st.tabs(
    [
        "💬 Technician WhatsApp (Frontline)",
        "🎛️ Telemetry & Knowledge Upload",
        "📚 3C Single Source of Truth",
        "📈 Manager & Token Analytics",
    ]
)

# Compute current PPQ telemetry anomalies once for status strips
active_anomalies = []
for k, (low, high, unit) in PPQ_LIMITS.items():
    val = ctx.telemetry.get(k, (low + high) / 2)
    if not (low <= val <= high):
        active_anomalies.append(f"`{k}={val}{unit}` (PPQ {low}–{high}{unit})")

# =====================================================================
# TAB 1: Technician WhatsApp (All Frontline Interaction & Guided Triage)
# =====================================================================
with tab_whatsapp:
    wa_left, wa_right = st.columns([1.42, 1], gap="large")

    with wa_left:
        if active_anomalies:
            st.warning("🟠 **Live Machine Telemetry Alert:** " + " • ".join(active_anomalies))
        else:
            st.success("🟢 **Live Machine Telemetry:** All 5 Sigmation PPQ parameters are currently within spec.")

        bubbles_html = []
        for m in st.session_state.wa_messages:
            is_bot = m.get("is_bot", False)
            sender_label = html.escape(m.get("sender", "Technician"))
            ts = html.escape(m.get("time", datetime.now().strftime("%H:%M")))
            body_html = _wa_format_text(m.get("text", ""))

            img_html = ""
            if m.get("image_uri"):
                img_html = (
                    f"<div style='margin:4px 0 6px 0;'>"
                    f"<img src='{m['image_uri']}' style='max-width:240px;border-radius:8px;display:block;'/>"
                    f"</div>"
                )

            usage_html = ""
            if m.get("usage"):
                u = m["usage"]
                usage_html = (
                    f"<div style='margin-top:6px;padding-top:4px;border-top:1px solid #ececec;"
                    f"font-size:11px;color:#667781;'>"
                    f"⚡ {html.escape(str(u['model']))} • {int(u['total_tokens']):,} tokens</div>"
                )

            if is_bot:
                bubbles_html.append(
                    f"<div style='display:flex;justify-content:flex-start;margin-bottom:10px;'>"
                    f"<div style='background:#FFFFFF;color:#111B21;padding:8px 12px;border-radius:0 10px 10px 10px;"
                    f"max-width:85%;box-shadow:0 1px 1px rgba(0,0,0,0.12);font-size:13.5px;line-height:1.45;'>"
                    f"<div style='font-size:12px;font-weight:700;color:#075E54;margin-bottom:3px;'>🤖 {sender_label}</div>"
                    f"{img_html}<div>{body_html}</div>{usage_html}"
                    f"<div style='text-align:right;font-size:10.5px;color:#667781;margin-top:4px;'>{ts}</div>"
                    f"</div></div>"
                )
            else:
                first_name = m.get("sender", "").split(" ")[0]
                name_color = SENDER_COLORS.get(first_name, "#075E54")
                bubbles_html.append(
                    f"<div style='display:flex;justify-content:flex-end;margin-bottom:10px;'>"
                    f"<div style='background:#DCF8C6;color:#111B21;padding:8px 12px;border-radius:10px 0 10px 10px;"
                    f"max-width:82%;box-shadow:0 1px 1px rgba(0,0,0,0.12);font-size:13.5px;line-height:1.45;'>"
                    f"<div style='font-size:12px;font-weight:700;color:{name_color};margin-bottom:3px;'>{sender_label}</div>"
                    f"{img_html}<div>{body_html}</div>"
                    f"<div style='text-align:right;font-size:10.5px;color:#667781;margin-top:4px;'>"
                    f"{ts} <span style='color:#34B7F1;font-weight:700;'>✓✓</span></div>"
                    f"</div></div>"
                )

        wa_frame = f"""
        <div style="border-radius:14px;overflow:hidden;border:1px solid #d1d7db;box-shadow:0 4px 16px rgba(0,0,0,0.08);font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
            <div style="background:#075E54;color:white;padding:12px 16px;display:flex;align-items:center;justify-content:space-between;">
                <div style="display:flex;align-items:center;gap:12px;">
                    <div style="width:40px;height:40px;border-radius:50%;background:#128C7E;display:flex;align-items:center;justify-content:center;font-size:20px;">📦</div>
                    <div>
                        <div style="font-weight:700;font-size:15px;">Sigmation Line-A Technicians</div>
                        <div style="font-size:12px;color:#d9fdd3;">Alex, Mei, Priya, Sam, Line-A AI Bot • Online</div>
                    </div>
                </div>
                <div style="font-size:18px;letter-spacing:6px;opacity:0.9;">📹 📞 ⋮</div>
            </div>
            <div style="background-color:#ECE5DD;background-image:radial-gradient(#d5cdc3 0.75px, transparent 0.75px);background-size:16px 16px;padding:16px;height:470px;overflow-y:auto;">
                <div style="text-align:center;margin-bottom:14px;">
                    <span style="background:#E1F3FB;color:#54656F;font-size:11px;padding:4px 10px;border-radius:8px;box-shadow:0 1px 1px rgba(0,0,0,0.08);">
                        TODAY • 🔒 Shop-Floor WhatsApp Triage (Guardrails & Auto-3C Active)
                    </span>
                </div>
                {''.join(bubbles_html)}
            </div>
        </div>
        """
        st.markdown(wa_frame, unsafe_allow_html=True)

        bot_msgs_with_tools = [m for m in st.session_state.wa_messages if m.get("tool_calls")]
        if bot_msgs_with_tools:
            latest_calls = bot_msgs_with_tools[-1]["tool_calls"]
            with st.expander(f"🔧 Latest Bot Tool Calls ({len(latest_calls)})"):
                st.json(latest_calls)

    with wa_right:
        with st.container(border=True):
            st.markdown("#### 👷 1. Technician Identity")
            wa_badge = st.selectbox(
                "Active Badge",
                options=list(TECHNICIAN_ROSTER.keys()),
                format_func=lambda b: f"{b} — {TECHNICIAN_ROSTER[b]['name']} [{TECHNICIAN_ROSTER[b]['tier']}]",
            )
            ctx.active_badge_id = wa_badge
            sender = TECHNICIAN_ROSTER[wa_badge]["name"]

            require_pin = st.checkbox("Require 4-digit Badge PIN", value=False)
            pin_ok = True
            if require_pin:
                entered_pin = st.text_input(
                    "Badge PIN",
                    type="password",
                    help="Demo PINs: OP-101=1111, OP-102=1112, TC-204=2222, EN-309=3333",
                )
                pin_ok = entered_pin == TECHNICIAN_ROSTER[wa_badge]["pin"]
                if not pin_ok:
                    st.warning("Enter valid PIN to send messages.")

        with st.container(border=True):
            st.markdown("#### 🎯 2. WhatsApp Guided Triage")
            g1, g2 = st.columns(2)
            sel_part = g1.selectbox("Part", ["F-box", "Insert Tray", "Accessory Box", "SIPP Box"])
            sel_symptom = g2.selectbox(
                "Symptom",
                [
                    "Fiber Tear Test < 80%",
                    "Glue Leakage / Stringing",
                    "Insufficient Glue on Flap",
                    "Skewed / Unclosed Flap",
                    "Box Jam / Crash",
                ],
            )

            photo_mode = st.radio("Defect Photo (optional)", ["None / Upload", "Snap Camera"], horizontal=True)
            wa_photo = (
                st.file_uploader(
                    "Attach defect photo (auto-resized <=1024px)",
                    type=["png", "jpg", "jpeg", "webp"],
                    key="wa_photo_uploader",
                )
                if photo_mode == "None / Upload"
                else st.camera_input("Capture defect photo")
            )
            wa_pil = Image.open(wa_photo) if wa_photo is not None else None
            if wa_pil is not None:
                st.image(wa_pil, caption="Attached photo", width=180)

            st.caption("1-Tap WhatsApp Quick Replies:")
            r1c1, r1c2 = st.columns(2)
            btn_tier0 = r1c1.button("⚡ !check (0 Tokens)", use_container_width=True, help="Instant PPQ & 3C check using 0 AI tokens")
            btn_diagnose = r1c2.button("🔍 !fix (AI Diagnose)", type="primary", use_container_width=True)

            r2c1, r2c2 = st.columns(2)
            btn_failed = r2c1.button("❌ Step 1 Failed", use_container_width=True)
            btn_closed = r2c2.button("✅ Confirmed Fixed", use_container_width=True)

        with st.container(border=True):
            custom_text = st.text_input(
                "Or send custom group message",
                placeholder="e.g. !fix glue stringing on nozzle 2",
            )
            btn_custom = st.button("➤ Send Custom Message", use_container_width=True)

        # --- Handle 0-Token Tier-0 Check directly inside WhatsApp ---
        if btn_tier0:
            if not pin_ok:
                st.error("Invalid Badge PIN.")
            else:
                now_hm = datetime.now().strftime("%H:%M")
                user_msg = f"!check {sel_part} — {sel_symptom}"
                st.session_state.wa_messages.append(
                    {"sender": f"{sender} ({wa_badge})", "is_bot": False, "time": now_hm, "text": user_msg}
                )
                t0 = ctx.run_tier0_check(f"{sel_part} {sel_symptom}")
                ctx.record_ops_event(wa_badge, "tier0_check", model="tier0_deterministic", tokens=0, note=f"{sel_part}: {sel_symptom}")

                lines = [f"⚡ **Instant PPQ & 3C Pre-Check** (`{sel_part} — {sel_symptom}`):"]
                if t0["quick_fixes"]:
                    lines.append("**Out-of-Spec Telemetry Actions:**")
                    for qf in t0["quick_fixes"]:
                        lines.append(f"• {qf}")
                else:
                    lines.append("• All 5 Sigmation telemetry parameters are within PPQ limits.")

                if t0["verified_3c_matches"]:
                    lines.append("\n**Verified (Status 4) 3C History:**")
                    for m3 in t0["verified_3c_matches"]:
                        lines.append(f"• **{m3['Concern']}** → Cause: {m3['Verified Cause']} | Fix: {m3['Proven Countermeasure']}")
                else:
                    lines.append("• Tap `🔍 !fix (AI Diagnose)` with a photo if deeper analysis is needed.")

                st.session_state.wa_messages.append(
                    {
                        "sender": "Line-A AI Bot",
                        "is_bot": True,
                        "time": now_hm,
                        "text": "\n".join(lines),
                        "usage": {"model": "tier0_deterministic", "total_tokens": 0},
                    }
                )
                st.rerun()

        # --- Handle AI WhatsApp Actions ---
        outbound_msg = None
        if btn_diagnose:
            outbound_msg = f"!fix [{sel_part}] {sel_symptom} — please check telemetry, PPQ & 3C and give my skill-tier action."
        elif btn_failed:
            outbound_msg = f"!fix Step 1 did not resolve [{sel_part}] {sel_symptom} — still failing. Next step or escalate?"
        elif btn_closed:
            outbound_msg = f"!fix Confirmed fixed! [{sel_part}] {sel_symptom} passed checks. Please close the active 3C row as Status 4."
        elif btn_custom:
            outbound_msg = custom_text.strip()

        if outbound_msg is not None:
            if not pin_ok:
                st.error("Invalid Badge PIN.")
            elif not api_key:
                st.error("Please enter your Gemini API Key in the sidebar or `.env` file.")
            elif not outbound_msg and wa_pil is None:
                st.warning("Type a message or attach a photo first.")
            else:
                now_hm = datetime.now().strftime("%H:%M")
                display_msg = outbound_msg or "Please diagnose the attached package photo."
                st.session_state.wa_messages.append(
                    {
                        "sender": f"{sender} ({wa_badge})",
                        "is_bot": False,
                        "time": now_hm,
                        "text": display_msg,
                        "image_uri": _pil_to_data_uri(wa_pil) if wa_pil is not None else None,
                    }
                )

                clean_text = display_msg[4:].strip() if display_msg.lower().startswith("!fix") else display_msg
                prompt = f"[WhatsApp Group Message from {sender}]: {clean_text or 'Please diagnose the attached package photo.'}"

                with st.spinner("Line-A AI Bot is typing..."):
                    agent = get_agent(api_key, model_name, smart_routing)
                    reply, calls = agent.send(prompt, image=wa_pil, badge_id=wa_badge)
                    usage = dict(agent.last_usage)

                st.session_state.wa_messages.append(
                    {
                        "sender": "Line-A AI Bot",
                        "is_bot": True,
                        "time": datetime.now().strftime("%H:%M"),
                        "text": reply,
                        "tool_calls": calls,
                        "usage": usage,
                    }
                )
                st.rerun()

# =====================================================================
# TAB 2: Engineering Control Center — Telemetry & Knowledge Uploads
# =====================================================================
with tab_eng:
    eng_left, eng_right = st.columns([1.05, 1.15], gap="large")

    with eng_left:
        st.subheader("🎛️ Live Sigmation Machine Telemetry (PPQ)")
        st.caption("Simulate or monitor live machine sensors read by the WhatsApp AI Agent.")
        t = ctx.telemetry
        t["pressure_bar"] = st.slider(
            "Pressure (bar) — PPQ: 3.5 ± 0.5 bar", 2.0, 5.0, float(t.get("pressure_bar", 3.5)), 0.1
        )
        t["tank_temp_c"] = st.slider(
            "Tank Temperature (°C) — PPQ: 160 ± 5°C", 140.0, 185.0, float(t.get("tank_temp_c", 160.0)), 1.0
        )
        t["hose_temp_c"] = st.slider(
            "Hose Temperature (°C) — PPQ: 165 ± 5°C", 145.0, 190.0, float(t.get("hose_temp_c", 165.0)), 1.0
        )
        t["nozzle_temp_c"] = st.slider(
            "Nozzle Temperature (°C) — PPQ: 170 ± 5°C", 150.0, 195.0, float(t.get("nozzle_temp_c", 170.0)), 1.0
        )
        t["holding_time_s"] = st.slider(
            "Holding Time (s) — PPQ: 0.2 – 1.5 s", 0.0, 2.5, float(t.get("holding_time_s", 0.8)), 0.1
        )
        st.caption(
            f"Fixed PPQ parameters: Conveyor Speed = `{FIXED_PPQ_PARAMS['conveyor_speed']}` | "
            f"Nozzle Size = `{FIXED_PPQ_PARAMS['nozzle_size_mm']} mm`"
        )

        out_of_spec = []
        for k, (low, high, unit) in PPQ_LIMITS.items():
            val = t.get(k, (low + high) / 2)
            if not (low <= val <= high):
                out_of_spec.append(f"**{k}**: {val} {unit} (PPQ: {low}–{high} {unit})")

        if out_of_spec:
            st.warning("Out-of-spec parameters detected:\n- " + "\n- ".join(out_of_spec))
        else:
            st.success("All telemetry parameters are within Sigmation PPQ limits.")

    with eng_right:
        st.subheader("📄 Background Knowledge Repository")
        st.caption(
            "Upload sanitized PPQ reports, Work Instructions, and SOPs (`.docx`, `.pptx`, `.pdf`, `.md`, `.txt`). "
            "Saved permanently to `data/knowledge_base/` and synced to Cloud Storage."
        )
        uploaded_docs = st.file_uploader(
            "Upload Office / PDF Documents",
            type=["docx", "pptx", "pdf", "md", "txt"],
            accept_multiple_files=True,
        )
        if uploaded_docs:
            if st.button("💾 Save Uploaded Docs to Knowledge Repo", type="primary", use_container_width=True):
                msg = ctx.save_background_documents([(f.name, f.getvalue()) for f in uploaded_docs])
                st.success(msg)
                st.rerun()

        saved_files = sorted(ctx.docs_by_name.keys())
        if saved_files:
            st.markdown("**Active Repository Files:**")
            for fname in saved_files:
                c_name, c_del = st.columns([5, 1])
                c_name.markdown(f"- 📄 `{fname}` ({len(ctx.docs_by_name[fname]):,} chars)")
                if c_del.button("Remove", key=f"del_{fname}"):
                    ctx.remove_knowledge_doc(fname)
                    st.rerun()
        else:
            st.info("No custom files uploaded yet — currently using built-in `sample_ppq_spec.md`.")

        st.divider()
        st.subheader("📊 3C Excel File Connection")
        three_c_path_input = st.text_input(
            "Live 3C Workbook Path (.xlsx)",
            value=str(ctx.three_c_path or DEFAULT_3C_PATH),
        )
        b_load_3c, b_reload_3c = st.columns(2)
        if b_load_3c.button("Connect 3C Path", use_container_width=True):
            st.info(ctx.set_3c_path(three_c_path_input))
        if b_reload_3c.button("🔄 Reload 3C from Disk / GCS", use_container_width=True):
            st.info(ctx.reload_3c_from_disk(force=True))

        if PENDING_3C_PATH.exists():
            pending_items = json.loads(PENDING_3C_PATH.read_text(encoding="utf-8"))
            if pending_items:
                st.warning(f"{len(pending_items)} 3C row(s) queued while Excel was open.")
                if st.button("⬆️ Sync Pending Rows to 3C Excel", use_container_width=True):
                    st.info(ctx.sync_pending_3c())
                    st.rerun()

# =====================================================================
# TAB 3: 3C Single Source of Truth
# =====================================================================
with tab_3c:
    st.subheader("📚 3C Sigmation — Live Single Source of Truth")
    st.caption(
        "Technicians raise & close issues via WhatsApp (auto-populating `Raise By`, `Action by`, and `Status 3/4`), "
        "while engineers review and refine countermeasures directly in Excel."
    )

    c1, c2, c3, c4 = st.columns(4)
    rows_3c = ctx.three_c_rows
    c1.metric("Total 3C Records", len(rows_3c))
    c2.metric("Verified (Status 4)", sum(1 for r in rows_3c if r.get("Status") == "4"))
    c3.metric("Pending Confirm (Status 3)", sum(1 for r in rows_3c if r.get("Status") == "3"))
    if c4.button("🔄 Refresh from Excel", use_container_width=True):
        ctx.reload_3c_from_disk(force=True)
        st.rerun()

    status_filter = st.multiselect(
        "Filter by Status",
        options=["4", "3", "2", "1", ""],
        default=["4", "3", "2", "1", ""],
        format_func=lambda s: f"Status {s}" if s else "Unspecified",
    )
    filtered = [r for r in rows_3c if r.get("Status", "") in status_filter]
    if filtered:
        st.dataframe(filtered, use_container_width=True, hide_index=True)
    else:
        st.info("No 3C records loaded or matching filter.")

# =====================================================================
# TAB 4: Factory Manager — Recovery & Token Analytics
# =====================================================================
with tab_manager:
    st.subheader("📈 Factory Manager — Technician Recovery & Token Governance")
    st.caption(
        "Tracks technician recovery outcomes, first-time fixes, escalations, frivolous-use blocks, "
        "and exact Gemini token consumption per incident and per technician."
    )

    incidents = ctx.ops_data.get("incidents", [])
    events = ctx.ops_data.get("events", [])

    total_inc = len(incidents)
    closed_inc = [i for i in incidents if str(i.get("status")) == "4"]
    ftf_count = sum(1 for i in closed_inc if i.get("first_time_fix"))
    ftf_rate = f"{(ftf_count / len(closed_inc) * 100):.0f}%" if closed_inc else "—"
    total_tok = ctx.total_shift_tokens()
    avg_tok_inc = f"{int(total_tok / total_inc):,}" if total_inc else "0"
    blocked_cnt = sum(1 for e in events if e.get("event_type") in ("blocked_frivolous", "rate_limited"))
    tier0_cnt = sum(1 for e in events if e.get("event_type") == "tier0_check")

    m1, m2, m3, m4, m5, m6 = st.columns(6)
    m1.metric("Total Incidents", total_inc)
    m2.metric("Closed (Status 4)", len(closed_inc))
    m3.metric("First-Time Fix Rate", ftf_rate)
    m4.metric("Shift Tokens Used", f"{total_tok:,}")
    m5.metric("Avg Tokens / Incident", avg_tok_inc)
    m6.metric("Blocked / Tier-0 Saves", f"{blocked_cnt} / {tier0_cnt}")

    st.markdown("#### 👷 Per-Technician Recovery & Token Utilization")
    tech_rows = []
    for badge_id, info in TECHNICIAN_ROSTER.items():
        raised = [i for i in incidents if i.get("raised_by_badge") == badge_id]
        closed = [i for i in incidents if i.get("closed_by_badge") == badge_id and str(i.get("status")) == "4"]
        ftf = sum(1 for i in closed if i.get("first_time_fix"))
        escalated = sum(1 for i in raised if i.get("escalated"))
        user_events = [e for e in events if e.get("badge_id") == badge_id]
        ai_calls = sum(1 for e in user_events if e.get("event_type") == "ai_call")
        user_tokens = sum(int(e.get("tokens", 0)) for e in user_events)
        blocked_u = sum(1 for e in user_events if e.get("event_type") in ("blocked_frivolous", "rate_limited"))
        involved = max(
            1,
            len({i["incident_id"] for i in incidents if i.get("raised_by_badge") == badge_id or i.get("closed_by_badge") == badge_id}),
        )
        avg_t = int(user_tokens / involved) if user_tokens > 0 else 0

        tech_rows.append(
            {
                "Badge": badge_id,
                "Technician": info["name"],
                "Competency Tier": info["tier"],
                "Issues Raised": len(raised),
                "Issues Closed": len(closed),
                "First-Time Fixes": ftf,
                "Escalations": escalated,
                "AI Calls": ai_calls,
                "Total Tokens": user_tokens,
                "Avg Tokens / Incident": avg_t,
                "Blocked Prompts": blocked_u,
            }
        )
    st.dataframe(tech_rows, use_container_width=True, hide_index=True)

    st.markdown("#### 🧾 Per-Incident Token & Recovery Breakdown")
    if incidents:
        inc_display = [
            {
                "Incident": i["incident_id"],
                "3C Row": i.get("row_3c") or "—",
                "Part": i.get("part", ""),
                "Concern": i.get("concern", ""),
                "Raised By": f"{i.get('raised_by_name', '')} ({i.get('raised_by_tier', '')})",
                "Closed By": i.get("closed_by_name") or "Open (Status 3)",
                "Status": f"Status {i.get('status', '3')}",
                "First-Time Fix": "✅ Yes"
                if i.get("first_time_fix")
                else ("⏳ Open" if str(i.get("status")) != "4" else "❌ Needed Retry/Escalation"),
                "Retries": i.get("retry_count", 0),
                "Escalated": "⚠️ Yes" if i.get("escalated") else "No",
                "Models Used": ", ".join(i.get("models_used", [])),
                "Total Tokens": i.get("total_tokens", 0),
            }
            for i in reversed(incidents)
        ]
        st.dataframe(inc_display, use_container_width=True, hide_index=True)
    else:
        st.info("No incidents tracked yet — run a diagnosis in Tab 1 (WhatsApp) to populate live metrics.")

    with st.expander("⚙️ Manager Budget & Governance Controls"):
        new_budget = st.slider(
            "Shift Token Budget Cap",
            min_value=10_000,
            max_value=500_000,
            value=int(ctx.shift_token_budget),
            step=10_000,
        )
        ctx.shift_token_budget = new_budget
        if st.button("🗑️ Clear Ops & Token Telemetry (Demo Reset)"):
            ctx.ops_data = {"incidents": [], "events": []}
            ctx.active_incident_id = None
            ctx._save_ops_data()
            st.rerun()
