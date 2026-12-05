import json
import os

import streamlit as st
from dotenv import load_dotenv
from PIL import Image

from agent import PackagingAgent
from tools import (
    DEFAULT_3C_PATH,
    FIXED_PPQ_PARAMS,
    KB_DIR,
    LOGS_PATH,
    PENDING_3C_PATH,
    PPQ_LIMITS,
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
                "text": "👋 Line-A Packaging Bot online. Send a photo or type `!fix <issue>` and I'll check the PPQ specs & live telemetry.",
            }
        ]
    if "agent" not in st.session_state:
        st.session_state.agent = None
    if "agent_key_model" not in st.session_state:
        st.session_state.agent_key_model = None


def get_agent(api_key: str, model: str) -> PackagingAgent:
    key_model = (api_key, model)
    if st.session_state.agent is None or st.session_state.agent_key_model != key_model:
        st.session_state.agent = PackagingAgent(api_key, model, st.session_state.ctx)
        st.session_state.agent_key_model = key_model
    return st.session_state.agent


init_state()

# --- Sidebar: Config, PPQ Upload & Demo Scenarios ---
with st.sidebar:
    st.header("⚙️ Configuration")
    api_key = st.text_input(
        "Gemini API Key",
        value=os.getenv("GEMINI_API_KEY", ""),
        type="password",
        help="Set GEMINI_API_KEY in .env or paste it here.",
    )
    model_name = st.selectbox(
        "Gemini Model",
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

    st.divider()
    st.header("📄 Background Knowledge Repo")
    st.caption(f"Saved permanently in `data/knowledge_base/`")
    uploaded_docs = st.file_uploader(
        "Add PPQ / SOPs / Manuals (DOCX, PPTX, PDF, MD, TXT)",
        type=["docx", "pptx", "pdf", "md", "txt"],
        accept_multiple_files=True,
    )
    if uploaded_docs:
        if st.button("💾 Save Uploaded Docs to Repo", use_container_width=True):
            msg = st.session_state.ctx.save_background_documents(
                [(f.name, f.getvalue()) for f in uploaded_docs]
            )
            st.success(msg)
            st.rerun()

    saved_files = sorted(st.session_state.ctx.docs_by_name.keys())
    if saved_files:
        for fname in saved_files:
            c_name, c_del = st.columns([4, 1])
            c_name.caption(f"📄 `{fname}`")
            if c_del.button("✕", key=f"del_{fname}", help=f"Remove {fname}"):
                st.session_state.ctx.remove_knowledge_doc(fname)
                st.rerun()
    else:
        st.caption("Using default `sample_ppq_spec.md`")

    st.divider()
    st.header("📊 3C Single Source of Truth")
    three_c_path_input = st.text_input(
        "Live 3C Excel Path (.xlsx)",
        value=str(st.session_state.ctx.three_c_path or DEFAULT_3C_PATH),
    )
    b_load_3c, b_reload_3c = st.columns(2)
    if b_load_3c.button("Connect Path", use_container_width=True):
        st.info(st.session_state.ctx.set_3c_path(three_c_path_input))
    if b_reload_3c.button("🔄 Reload 3C", use_container_width=True):
        st.info(st.session_state.ctx.reload_3c_from_disk(force=True))

    total_3c = len(st.session_state.ctx.three_c_rows)
    verified_3c = sum(1 for r in st.session_state.ctx.three_c_rows if r.get("Status") == "4")
    st.caption(
        f"Active: `{st.session_state.ctx.three_c_source_name}` — "
        f"**{total_3c}** rows (**{verified_3c}** verified Status 4)"
    )

    if PENDING_3C_PATH.exists():
        pending_items = json.loads(PENDING_3C_PATH.read_text(encoding="utf-8"))
        if pending_items:
            st.warning(f"{len(pending_items)} 3C row(s) queued (Excel was open).")
            if st.button("⬆️ Sync Pending to 3C Excel", use_container_width=True):
                st.info(st.session_state.ctx.sync_pending_3c())
                st.rerun()

    st.divider()
    st.header("🎬 Demo Presets")
    selected_scenario = st.selectbox("Load machine state", list(SCENARIOS.keys()))
    if SCENARIOS[selected_scenario] is not None:
        for k, v in SCENARIOS[selected_scenario].items():
            st.session_state.ctx.telemetry[k] = v

    if st.button("Reset Conversation", use_container_width=True):
        st.session_state.messages = []
        st.session_state.wa_messages = [st.session_state.wa_messages[0]]
        st.session_state.agent = None
        st.rerun()

# --- Main Header ---
st.title("📦 Packaging Line AI Troubleshooter")
st.caption("Multimodal Gemini Agent grounded in your PPQ Report, live machine telemetry, and shift logs.")

tab_dashboard, tab_whatsapp, tab_3c = st.tabs(
    ["🔧 Line Dashboard & Agent", "💬 WhatsApp Group Simulator", "📚 3C Single Source of Truth"]
)

with tab_dashboard:
    left_col, right_col = st.columns([1, 1.3], gap="large")

    # --- Left Column: Image Upload + Live Telemetry ---
    with left_col:
        st.subheader("1. Package Defect Sample")
        input_mode = st.radio("Image source", ["Upload Photo", "Use Camera"], horizontal=True)
        uploaded_img = (
            st.file_uploader("Upload defect image", type=["png", "jpg", "jpeg", "webp"])
            if input_mode == "Upload Photo"
            else st.camera_input("Capture package photo")
        )
        pil_image = Image.open(uploaded_img) if uploaded_img is not None else None
        if pil_image is not None:
            st.image(pil_image, caption="Current package sample", use_container_width=True)

        st.subheader("2. Sigmation Machine Telemetry (PPQ)")
        t = st.session_state.ctx.telemetry
        t["pressure_bar"] = st.slider(
            "Pressure (bar) — PPQ: 3.5 ± 0.5 bar",
            2.0,
            5.0,
            float(t.get("pressure_bar", 3.5)),
            0.1,
        )
        t["tank_temp_c"] = st.slider(
            "Tank Temperature (°C) — PPQ: 160 ± 5°C",
            140.0,
            185.0,
            float(t.get("tank_temp_c", 160.0)),
            1.0,
        )
        t["hose_temp_c"] = st.slider(
            "Hose Temperature (°C) — PPQ: 165 ± 5°C",
            145.0,
            190.0,
            float(t.get("hose_temp_c", 165.0)),
            1.0,
        )
        t["nozzle_temp_c"] = st.slider(
            "Nozzle Temperature (°C) — PPQ: 170 ± 5°C",
            150.0,
            195.0,
            float(t.get("nozzle_temp_c", 170.0)),
            1.0,
        )
        t["holding_time_s"] = st.slider(
            "Holding Time (s) — PPQ: 0.2 – 1.5 s",
            0.0,
            2.5,
            float(t.get("holding_time_s", 0.8)),
            0.1,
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

    # --- Right Column: Agent Chat & Tool Trace ---
    with right_col:
        st.subheader("3. Technician AI Assistant")

        q1, q2, q3 = st.columns(3)
        quick_prompt = None
        if q1.button("🔍 Diagnose Issue", use_container_width=True):
            quick_prompt = (
                "Inspect the uploaded package (if provided) and current machine telemetry. "
                "Compare against the PPQ report and give me a ranked fix plan."
            )
        if q2.button("🔄 Step 1 Failed", use_container_width=True):
            quick_prompt = (
                "I tried your first recommended step, but the packaging defect is still happening. "
                "What is the next most likely root cause and fix?"
            )
        if q3.button("📝 Add Fix to 3C", use_container_width=True):
            quick_prompt = (
                "Please populate a new row in the 3C Sigmation Excel list with the concern, root cause, "
                "and countermeasure we discussed (Status 3: pending engineer confirmation)."
            )

        for msg in st.session_state.messages:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])
                if msg.get("tool_calls"):
                    with st.expander(f"🔧 Agent Tool Calls ({len(msg['tool_calls'])})"):
                        st.json(msg["tool_calls"])

        user_input = st.chat_input("Describe the defect or ask the agent...")
        prompt_to_send = quick_prompt or user_input

        if prompt_to_send:
            if not api_key:
                st.error("Please enter your Gemini API Key in the sidebar or `.env` file.")
            else:
                st.session_state.messages.append({"role": "user", "content": prompt_to_send})
                with st.chat_message("user"):
                    st.markdown(prompt_to_send)

                with st.chat_message("assistant"):
                    with st.spinner("Inspecting package, telemetry, and PPQ specs..."):
                        agent = get_agent(api_key, model_name)
                        reply, calls = agent.send(prompt_to_send, image=pil_image)
                        st.markdown(reply)
                        if calls:
                            with st.expander(f"🔧 Agent Tool Calls ({len(calls)})"):
                                st.json(calls)
                st.session_state.messages.append(
                    {"role": "assistant", "content": reply, "tool_calls": calls}
                )

        with st.expander("📋 Recent Shift Maintenance Logs"):
            if LOGS_PATH.exists():
                st.json(json.loads(LOGS_PATH.read_text(encoding="utf-8")))
            else:
                st.info("No maintenance logs recorded yet.")

with tab_whatsapp:
    st.subheader("💬 Line-A Technicians — WhatsApp Group (Live AI)")
    st.caption(
        "Simulates your factory WhatsApp group using the real Gemini agent, active PPQ Report, and telemetry from the dashboard."
    )

    wa_left, wa_right = st.columns([1.4, 1], gap="large")

    with wa_left:
        chat_box = st.container(height=430, border=True)
        with chat_box:
            for m in st.session_state.wa_messages:
                role = "assistant" if m.get("is_bot") else "user"
                avatar = "🤖" if m.get("is_bot") else "👷"
                with st.chat_message(role, avatar=avatar):
                    st.markdown(f"**{m['sender']}**")
                    if m.get("image") is not None:
                        st.image(m["image"], width=240)
                    st.markdown(m["text"])
                    if m.get("tool_calls"):
                        with st.expander(f"🔧 Tools used ({len(m['tool_calls'])})"):
                            st.json(m["tool_calls"])

    with wa_right:
        sender = st.selectbox(
            "Post as Technician",
            ["Alex (Operator)", "Priya (Lead Tech)", "Sam (QA)"],
        )
        wa_photo = st.file_uploader(
            "Attach package photo (optional)",
            type=["png", "jpg", "jpeg", "webp"],
            key="wa_photo_uploader",
        )
        wa_pil = Image.open(wa_photo) if wa_photo is not None else None
        if wa_pil is not None:
            st.image(wa_pil, caption="Attachment preview", width=200)

        wa_text = st.text_area(
            "Group message",
            placeholder="!fix seeing wrinkled seals on Line A after film roll change",
            height=90,
        )

        b1, b2 = st.columns(2)
        send_wa = b1.button("Send to Group", type="primary", use_container_width=True)
        sample_wa = b2.button("Use Sample `!fix`", use_container_width=True)

        if sample_wa:
            wa_text = "!fix F-Box fiber tear test is below 80% on Line A — what should I check first?"
            send_wa = True

        if send_wa:
            if not api_key:
                st.error("Please enter your Gemini API Key in the sidebar or `.env` file.")
            elif not wa_text.strip() and wa_pil is None:
                st.warning("Type a message or attach a photo first.")
            else:
                msg_text = wa_text.strip() or "Please diagnose the attached package photo."
                st.session_state.wa_messages.append(
                    {"sender": sender, "is_bot": False, "text": msg_text, "image": wa_pil}
                )

                clean_text = (
                    msg_text[4:].strip() if msg_text.lower().startswith("!fix") else msg_text
                )
                prompt = f"[WhatsApp Group Message from {sender}]: {clean_text or 'Please diagnose the attached package photo.'}"

                with st.spinner("Line-A AI Bot is typing..."):
                    agent = get_agent(api_key, model_name)
                    reply, calls = agent.send(prompt, image=wa_pil)

                st.session_state.wa_messages.append(
                    {
                        "sender": "Line-A AI Bot",
                        "is_bot": True,
                        "text": reply,
                        "tool_calls": calls,
                    }
                )
                st.rerun()

with tab_3c:
    st.subheader("📚 3C Sigmation — Live Single Source of Truth")
    st.caption(
        "Both AI-logged fixes (Status 3: pending confirmation) and manual engineer updates in Excel "
        "(Status 4: verified effective) live in the same `3C Sigmation` sheet."
    )

    c1, c2, c3, c4 = st.columns(4)
    rows_3c = st.session_state.ctx.three_c_rows
    c1.metric("Total 3C Records", len(rows_3c))
    c2.metric("Verified (Status 4)", sum(1 for r in rows_3c if r.get("Status") == "4"))
    c3.metric("Pending Confirm (Status 3)", sum(1 for r in rows_3c if r.get("Status") == "3"))
    if c4.button("🔄 Refresh from Excel", use_container_width=True):
        st.session_state.ctx.reload_3c_from_disk(force=True)
        st.rerun()

    status_filter = st.multiselect(
        "Filter by Status",
        options=["4", "3", "2", "1", ""],
        default=["4", "3", "2", "1", ""],
        format_func=lambda s: f"Status {s}" if s else "Unspecified",
    )
    filtered = [r for r in rows_3c if r.get("Status", "") in status_filter]
    if filtered:
        st.dataframe(
            filtered,
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("No 3C records loaded or matching filter.")
