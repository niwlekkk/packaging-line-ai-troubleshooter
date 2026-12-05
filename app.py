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
    LOGS_PATH,
    PENDING_3C_PATH,
    PPQ_LIMITS,
    TECHNICIAN_ROSTER,
    PackagingContext,
)

load_dotenv()

st.set_page_config(
    page_title="Packaging Line AI Troubleshooter",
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


def init_state() -> None:
    if "ctx" not in st.session_state:
        st.session_state.ctx = PackagingContext()
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "wa_messages" not in st.session_state:
        st.session_state.wa_messages = [
            {
                "sender": "Line-A AI Bot",
                "is_bot": True,
                "time": datetime.now().strftime("%H:%M"),
                "text": "👋 Line-A Packaging Bot online. Post a photo or `!fix <issue>` — I'll check PPQ & 3C, tailor steps to your skill tier, and auto-log to 3C.",
            }
        ]
    if "agent" not in st.session_state:
        st.session_state.agent = None
    if "agent_key_model" not in st.session_state:
        st.session_state.agent_key_model = None
    if "tier0_result" not in st.session_state:
        st.session_state.tier0_result = None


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


init_state()
ctx: PackagingContext = st.session_state.ctx

# --- Sidebar: Technician Roster, Token Optimizer, Docs & 3C ---
with st.sidebar:
    st.header("👷 Technician Sign-In")
    badge_options = list(TECHNICIAN_ROSTER.keys())
    active_badge = st.selectbox(
        "Active Badge",
        options=badge_options,
        format_func=lambda b: f"{b} — {TECHNICIAN_ROSTER[b]['name']} [{TECHNICIAN_ROSTER[b]['tier']}]",
    )
    ctx.active_badge_id = active_badge

    require_pin = st.checkbox("Enforce Badge PIN", value=False)
    pin_ok = True
    if require_pin:
        entered_pin = st.text_input(
            "Enter 4-digit PIN",
            type="password",
            help="Demo PINs: OP-101=1111, OP-102=1112, TC-204=2222, EN-309=3333",
        )
        pin_ok = entered_pin == TECHNICIAN_ROSTER[active_badge]["pin"]
        if not pin_ok:
            st.warning("Enter valid badge PIN to unlock AI calls.")

    st.divider()
    st.header("⚡ Model & Token Optimizer")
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
        "Smart Routing (use flash-lite for closures/follow-ups)",
        value=True,
    )
    used_tokens = ctx.total_shift_tokens()
    budget_pct = min(1.0, used_tokens / max(1, ctx.shift_token_budget))
    st.progress(budget_pct, text=f"Shift Tokens: {used_tokens:,} / {ctx.shift_token_budget:,}")

    st.divider()
    st.header("📄 Background Knowledge Repo")
    st.caption("Saved permanently in `data/knowledge_base/`")
    uploaded_docs = st.file_uploader(
        "Add PPQ / SOPs / Manuals (DOCX, PPTX, PDF, MD, TXT)",
        type=["docx", "pptx", "pdf", "md", "txt"],
        accept_multiple_files=True,
    )
    if uploaded_docs:
        if st.button("💾 Save Uploaded Docs to Repo", use_container_width=True):
            msg = ctx.save_background_documents([(f.name, f.getvalue()) for f in uploaded_docs])
            st.success(msg)
            st.rerun()

    saved_files = sorted(ctx.docs_by_name.keys())
    if saved_files:
        for fname in saved_files:
            c_name, c_del = st.columns([4, 1])
            c_name.caption(f"📄 `{fname}`")
            if c_del.button("✕", key=f"del_{fname}", help=f"Remove {fname}"):
                ctx.remove_knowledge_doc(fname)
                st.rerun()
    else:
        st.caption("Using default `sample_ppq_spec.md`")

    st.divider()
    st.header("📊 3C Single Source of Truth")
    three_c_path_input = st.text_input(
        "Live 3C Excel Path (.xlsx)",
        value=str(ctx.three_c_path or DEFAULT_3C_PATH),
    )
    b_load_3c, b_reload_3c = st.columns(2)
    if b_load_3c.button("Connect Path", use_container_width=True):
        st.info(ctx.set_3c_path(three_c_path_input))
    if b_reload_3c.button("🔄 Reload 3C", use_container_width=True):
        st.info(ctx.reload_3c_from_disk(force=True))

    total_3c = len(ctx.three_c_rows)
    verified_3c = sum(1 for r in ctx.three_c_rows if r.get("Status") == "4")
    st.caption(
        f"Active: `{ctx.three_c_source_name}` — "
        f"**{total_3c}** rows (**{verified_3c}** verified Status 4)"
    )

    if PENDING_3C_PATH.exists():
        pending_items = json.loads(PENDING_3C_PATH.read_text(encoding="utf-8"))
        if pending_items:
            st.warning(f"{len(pending_items)} 3C row(s) queued (Excel was open).")
            if st.button("⬆️ Sync Pending to 3C Excel", use_container_width=True):
                st.info(ctx.sync_pending_3c())
                st.rerun()

    st.divider()
    st.header("🎬 Demo Presets")
    selected_scenario = st.selectbox("Load machine state", list(SCENARIOS.keys()))
    if SCENARIOS[selected_scenario] is not None:
        for k, v in SCENARIOS[selected_scenario].items():
            ctx.telemetry[k] = v

    if st.button("Reset Conversation", use_container_width=True):
        st.session_state.messages = []
        st.session_state.wa_messages = [st.session_state.wa_messages[0]]
        if st.session_state.agent is not None:
            st.session_state.agent.reset_context()
        ctx.active_incident_id = None
        st.rerun()

# --- Main Header ---
st.title("📦 Sigmation Packaging Line AI Troubleshooter")
st.caption(
    f"Signed in as **{TECHNICIAN_ROSTER[active_badge]['name']}** (`{TECHNICIAN_ROSTER[active_badge]['tier']}`) "
    "— Grounded in Sigmation PPQ specs & live 3C Single Source of Truth."
)

tab_dashboard, tab_whatsapp, tab_3c, tab_manager = st.tabs(
    [
        "🔧 Line Dashboard & Agent",
        "💬 WhatsApp Group Simulator",
        "📚 3C Single Source of Truth",
        "📈 Manager & Token Analytics",
    ]
)

# =====================================================================
# TAB 1: Line Dashboard & Guided Technician Agent
# =====================================================================
with tab_dashboard:
    left_col, right_col = st.columns([1, 1.35], gap="large")

    with left_col:
        st.subheader("1. Package Defect Sample")
        input_mode = st.radio("Image source", ["Upload Photo", "Use Camera"], horizontal=True)
        uploaded_img = (
            st.file_uploader("Upload defect image (auto-resized <=1024px)", type=["png", "jpg", "jpeg", "webp"])
            if input_mode == "Upload Photo"
            else st.camera_input("Capture package photo")
        )
        pil_image = Image.open(uploaded_img) if uploaded_img is not None else None
        if pil_image is not None:
            st.image(pil_image, caption=f"Sample ({pil_image.size[0]}×{pil_image.size[1]} px)", use_container_width=True)

        st.subheader("2. Sigmation Machine Telemetry (PPQ)")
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
            st.success("All telemetry parameters are within PPQ limits.")

    with right_col:
        st.subheader("3. Guided Triage & AI Assistant")

        g1, g2 = st.columns(2)
        sel_part = g1.selectbox("Part", ["F-box", "Insert Tray", "Accessory Box", "SIPP Box"])
        sel_symptom = g2.selectbox(
            "Observed Symptom",
            [
                "Fiber Tear Test < 80%",
                "Glue Leakage / Stringing",
                "Insufficient Glue on Closing Flap",
                "Skewed / Unclosed Flap",
                "Box Jam / Crash",
            ],
        )

        q0, q1, q2, q3 = st.columns(4)
        quick_prompt = None
        if q0.button("⚡ 0-Token Check", use_container_width=True, help="Instant deterministic check using 0 LLM tokens"):
            st.session_state.tier0_result = ctx.run_tier0_check(f"{sel_part} {sel_symptom}")
            ctx.record_ops_event(active_badge, "tier0_check", model="tier0_deterministic", tokens=0, note=f"{sel_part}: {sel_symptom}")
        if q1.button("🔍 AI Diagnose", type="primary", use_container_width=True):
            quick_prompt = (
                f"Part: {sel_part}. Symptom: {sel_symptom}. "
                f"Inspect any attached photo and telemetry against PPQ & 3C, and give me my skill-appropriate fix plan."
            )
        if q2.button("❌ Step 1 Failed", use_container_width=True):
            quick_prompt = (
                f"Step 1 did not resolve the {sel_part} ({sel_symptom}) issue — it is still failing. "
                f"What is the next hypothesis or escalation?"
            )
        if q3.button("✅ Confirm Fixed", use_container_width=True):
            quick_prompt = (
                f"Confirmed fixed! {sel_part} ({sel_symptom}) passed checks. "
                f"Please close our active 3C row as Status 4."
            )

        if st.session_state.tier0_result is not None:
            t0 = st.session_state.tier0_result
            with st.container(border=True):
                st.markdown("**⚡ Tier-0 Instant Pre-Check (0 Gemini Tokens Used)**")
                if t0["anomalies"]:
                    st.markdown("Out-of-spec telemetry:\n- " + "\n- ".join(t0["quick_fixes"]))
                else:
                    st.markdown("- All 5 telemetry readings are within PPQ limits — likely mechanical, nozzle clog, or incoming material.")
                if t0["verified_3c_matches"]:
                    st.caption("Matching Verified (Status 4) 3C Countermeasures:")
                    st.dataframe(t0["verified_3c_matches"], use_container_width=True, hide_index=True)

        for msg in st.session_state.messages:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])
                if msg.get("usage"):
                    u = msg["usage"]
                    st.caption(f"⚡ Model: `{u['model']}` | Tokens: **{u['total_tokens']:,}** (in: {u['prompt_tokens']:,}, out: {u['output_tokens']:,})")
                if msg.get("tool_calls"):
                    with st.expander(f"🔧 Agent Tool Calls ({len(msg['tool_calls'])})"):
                        st.json(msg["tool_calls"])

        user_input = st.chat_input("Or describe the packaging issue...")
        prompt_to_send = quick_prompt or user_input

        if prompt_to_send:
            if not pin_ok:
                st.error("Please enter the valid 4-digit PIN for the selected badge in the sidebar.")
            elif not api_key:
                st.error("Please enter your Gemini API Key in the sidebar or `.env` file.")
            else:
                st.session_state.messages.append({"role": "user", "content": prompt_to_send})
                with st.chat_message("user"):
                    st.markdown(prompt_to_send)

                with st.chat_message("assistant"):
                    with st.spinner("Running guardrails, routing model, and checking PPQ/3C..."):
                        agent = get_agent(api_key, model_name, smart_routing)
                        reply, calls = agent.send(prompt_to_send, image=pil_image, badge_id=active_badge)
                        usage = dict(agent.last_usage)
                        st.markdown(reply)
                        st.caption(
                            f"⚡ Model: `{usage['model']}` | Tokens: **{usage['total_tokens']:,}** "
                            f"(in: {usage['prompt_tokens']:,}, out: {usage['output_tokens']:,})"
                        )
                        if calls:
                            with st.expander(f"🔧 Agent Tool Calls ({len(calls)})"):
                                st.json(calls)
                st.session_state.messages.append(
                    {"role": "assistant", "content": reply, "tool_calls": calls, "usage": usage}
                )
                st.rerun()

# =====================================================================
# TAB 2: WhatsApp Group Simulator (Authentic WhatsApp UI)
# =====================================================================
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
    safe = re.sub(r"`([^`]+)`", r"<code style='background:#f0f2f5;padding:1px 4px;border-radius:4px;font-size:12px;'>\1</code>", safe)
    return safe.replace("\n", "<br>")


SENDER_COLORS = {
    "Alex": "#128C7E",
    "Mei": "#D97706",
    "Priya": "#7C3AED",
    "Sam": "#2563EB",
}

with tab_whatsapp:
    wa_left, wa_right = st.columns([1.45, 1], gap="large")

    with wa_left:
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
                    f"max-width:84%;box-shadow:0 1px 1px rgba(0,0,0,0.12);font-size:13.5px;line-height:1.45;'>"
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
            <div style="background-color:#ECE5DD;background-image:radial-gradient(#d5cdc3 0.75px, transparent 0.75px);background-size:16px 16px;padding:16px;height:460px;overflow-y:auto;">
                <div style="text-align:center;margin-bottom:14px;">
                    <span style="background:#E1F3FB;color:#54656F;font-size:11px;padding:4px 10px;border-radius:8px;box-shadow:0 1px 1px rgba(0,0,0,0.08);">
                        TODAY • 🔒 End-to-end shop-floor group (AI Guardrails Active)
                    </span>
                </div>
                {''.join(bubbles_html)}
            </div>
        </div>
        """
        st.markdown(wa_frame, unsafe_allow_html=True)

        # Keep latest bot tool calls inspectable below the phone frame without cluttering chat bubbles
        bot_msgs_with_tools = [m for m in st.session_state.wa_messages if m.get("tool_calls")]
        if bot_msgs_with_tools:
            latest_calls = bot_msgs_with_tools[-1]["tool_calls"]
            with st.expander(f"🔧 Latest Bot Tool Calls ({len(latest_calls)})"):
                st.json(latest_calls)

    with wa_right:
        st.markdown("#### 📱 Send Message to Group")
        wa_badge = st.selectbox(
            "Post as Technician Badge",
            options=list(TECHNICIAN_ROSTER.keys()),
            format_func=lambda b: f"{b} — {TECHNICIAN_ROSTER[b]['name']} [{TECHNICIAN_ROSTER[b]['tier']}]",
            key="wa_badge_select",
        )
        sender = TECHNICIAN_ROSTER[wa_badge]["name"]

        wa_photo = st.file_uploader(
            "📎 Attach package photo (auto-resized <=1024px)",
            type=["png", "jpg", "jpeg", "webp"],
            key="wa_photo_uploader",
        )
        wa_pil = Image.open(wa_photo) if wa_photo is not None else None
        if wa_pil is not None:
            st.image(wa_pil, caption="Photo attachment preview", width=200)

        wa_text = st.text_area(
            "Message",
            placeholder="Type a message... e.g. !fix F-Box fiber tear test is below 80% on Line A",
            height=90,
        )

        b1, b2, b3 = st.columns(3)
        send_wa = b1.button("➤ Send", type="primary", use_container_width=True)
        sample_wa = b2.button("Sample `!fix`", use_container_width=True)
        close_wa = b3.button("Sample Close", use_container_width=True)

        if sample_wa:
            wa_text = "!fix F-Box fiber tear test is below 80% on Line A — what should I check first?"
            send_wa = True
        elif close_wa:
            wa_text = "!fix Confirmed fixed! Restored setpoints and fiber tear test passed >80%. Please close the 3C row."
            send_wa = True

        if send_wa:
            if not api_key:
                st.error("Please enter your Gemini API Key in the sidebar or `.env` file.")
            elif not wa_text.strip() and wa_pil is None:
                st.warning("Type a message or attach a photo first.")
            else:
                now_hm = datetime.now().strftime("%H:%M")
                msg_text = wa_text.strip() or "Please diagnose the attached package photo."
                st.session_state.wa_messages.append(
                    {
                        "sender": f"{sender} ({wa_badge})",
                        "is_bot": False,
                        "time": now_hm,
                        "text": msg_text,
                        "image_uri": _pil_to_data_uri(wa_pil) if wa_pil is not None else None,
                    }
                )

                clean_text = msg_text[4:].strip() if msg_text.lower().startswith("!fix") else msg_text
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
# TAB 3: 3C Single Source of Truth
# =====================================================================
with tab_3c:
    st.subheader("📚 3C Sigmation — Live Single Source of Truth")
    st.caption(
        "Both AI-logged fixes (Status 3: pending confirmation) and manual engineer updates in Excel "
        "(Status 4: verified effective) live in the same `3C Sigmation` sheet."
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
        "Tracks recovery effectiveness, first-time fixes, escalations, frivolous-use blocks, "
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
        involved = max(1, len({i["incident_id"] for i in incidents if i.get("raised_by_badge") == badge_id or i.get("closed_by_badge") == badge_id}))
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
                "First-Time Fix": "✅ Yes" if i.get("first_time_fix") else ("⏳ Open" if str(i.get("status")) != "4" else "❌ Needed Retry/Escalation"),
                "Retries": i.get("retry_count", 0),
                "Escalated": "⚠️ Yes" if i.get("escalated") else "No",
                "Models Used": ", ".join(i.get("models_used", [])),
                "Total Tokens": i.get("total_tokens", 0),
            }
            for i in reversed(incidents)
        ]
        st.dataframe(inc_display, use_container_width=True, hide_index=True)
    else:
        st.info("No incidents tracked yet — run a diagnosis in Tab 1 or Tab 2 to populate live metrics.")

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
