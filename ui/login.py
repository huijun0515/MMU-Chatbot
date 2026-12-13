"""
Demo login gate for the Campus Assistant.

This is a MOCK, format-only gate for the FYP demo — it is NOT real authentication
and is deliberately not a copy of MMU's real CLiC portal. It checks only that the
User ID looks valid (11 alphanumeric characters with at least one letter and one
digit) and the password is at least 6 characters, then lets the visitor in. No
credentials are stored, checked against any system, or sent anywhere.

Usage (in app.py, right after inject_css() and before the logo / navigation):

    from ui.login import require_login
    require_login()   # renders the login screen and st.stop()s until signed in
"""

import streamlit as st

USER_ID_LEN = 11
PASSWORD_MIN = 6


def is_authenticated():
    return bool(st.session_state.get("demo_authed"))


def logout():
    st.session_state.pop("demo_authed", None)


def _valid_user_id(uid):
    """11 characters, all letters/digits, with at least one letter AND one digit."""
    return (
        len(uid) == USER_ID_LEN
        and uid.isalnum()
        and any(c.isalpha() for c in uid)
        and any(c.isdigit() for c in uid)
    )


_LOGIN_CSS = """
<style>
/* The login screen stands alone: no sidebar, no top chrome. */
[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"],
[data-testid="stHeader"], #MainMenu { display: none !important; }
/* Subtle paper texture behind the card, like a classic portal page. */
[data-testid="stAppViewContainer"] {
    background-color: #FAF9F7;
    background-image:
        repeating-linear-gradient(135deg, rgba(0,0,0,.012) 0 1px, transparent 1px 5px),
        repeating-linear-gradient(45deg, rgba(0,0,0,.009) 0 1px, transparent 1px 6px); }
.block-container { max-width: 720px; padding-top: 3.2rem; }

/* The whole card is one keyed container, so it really wraps the widgets. */
.st-key-login_card {
    background: #FFFFFF; border: 1px solid #AAAAAA; border-radius: 4px;
    padding: 34px 80px 26px; box-shadow: 0 5px 13px rgba(0,0,0,.22); }
.st-key-login_card [data-testid="stImage"] { display: flex; justify-content: center; }
.st-key-login_card [data-testid="stImage"] img { height: 72px; width: auto; }
.login-title { text-align: center; font-size: 1.85rem; font-weight: 700; color: #111;
    margin: 8px 0 24px; }
/* White inputs with a thin grey border, like the reference layout. */
.st-key-login_card div[data-baseweb="input"] {
    background: #FFFFFF !important; border: 1px solid #999 !important; border-radius: 3px !important; }
.st-key-login_card div[data-baseweb="input"]:focus-within { border-color: #555 !important; }
.st-key-login_card [data-testid="stTextInput"] input { background: #FFFFFF !important; }
.st-key-login_card [data-testid="stTextInput"] label { font-size: .88rem; color: #222; }
/* Dark "Sign In" button spanning the card. */
.st-key-login_card [data-testid="stFormSubmitButton"] button {
    width: 100%; background: #302D29 !important; border: 0 !important; border-radius: 4px;
    min-height: 40px; font-weight: 700; font-size: .95rem; color: #FFFFFF !important; }
.st-key-login_card [data-testid="stFormSubmitButton"] button:hover { background: #45413D !important; }
/* Thin divider under the form. */
.login-divider { border: none; border-top: 1px solid #AAA; margin: 14px 0 10px; }
/* Centre the screen-reader checkbox row. */
.st-key-login_sr { display: flex; justify-content: center; margin-top: 2px; }
.st-key-login_sr label { font-size: .85rem; color: #333; }
/* Streamlit wraps each element in a column-flex block: centre the logo and checkbox rows. */
.st-key-login_card [data-testid="stElementContainer"]:has([data-testid="stImage"]) { align-self: center; }
.st-key-login_sr { align-items: center; }
/* The login card is a fixed light design: pin its colours so a dark browser theme
   doesn't put light-grey text on the white inputs. */
.st-key-login_card [data-testid="stTextInput"] input {
    color: #111 !important; -webkit-text-fill-color: #111 !important; caret-color: #111; }
.st-key-login_card [data-testid="stTextInput"] input::placeholder {
    color: #8A8F98 !important; -webkit-text-fill-color: #8A8F98 !important; }
.st-key-login_card [data-testid="stTextInput"] button { background: #FFFFFF !important; color: #333 !important; }
.st-key-login_card [data-testid="InputInstructions"] { color: #8A8F98 !important; }
.st-key-login_card [data-testid="stForm"] { border-color: #D6D6D6 !important; }
.st-key-login_sr label, .st-key-login_sr label p { color: #333 !important; }
.st-key-login_sr label span:first-child { background-color: #FFFFFF; border-color: #999 !important; }
.login-note { color: #6B7280; font-size: .8rem; text-align: center; margin-top: 10px; }
.login-foot { color: #9AA0A6; font-size: .72rem; text-align: center; margin-top: 18px; line-height: 1.5; }
</style>
"""


def require_login():
    """Show the demo login screen and stop the app until the visitor signs in."""
    if is_authenticated():
        return

    st.markdown(_LOGIN_CSS, unsafe_allow_html=True)

    with st.container(key="login_card"):
        try:
            st.image("mmu_logo.png", width=170)
        except Exception:
            pass
        st.markdown("<div class='login-title'>Campus Assistant</div>", unsafe_allow_html=True)

        with st.form("login_form"):
            uid = st.text_input("User ID", max_chars=USER_ID_LEN, placeholder="e.g. MMU12345ABC")
            pw = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign In", type="primary")

        if submitted:
            if not _valid_user_id(uid):
                st.error("User ID must be exactly 11 characters and contain both letters and numbers.")
            elif len(pw) < PASSWORD_MIN:
                st.error(f"Password must be at least {PASSWORD_MIN} characters.")
            else:
                st.session_state.demo_authed = True
                st.rerun()

        st.markdown("<hr class='login-divider'>", unsafe_allow_html=True)
        with st.container(key="login_sr"):
            st.checkbox("Enable Screen Reader Mode", key="sr_mode")
        st.markdown(
            "<div class='login-note'>Sign in with any 11-character ID (letters + numbers) "
            "and a 6+ character password.</div>",
            unsafe_allow_html=True,
        )
        st.markdown(
            "<div class='login-foot'>Unofficial student project · demo login for the MMU Campus Assistant FYP · "
            "not connected to any real MMU system.</div>",
            unsafe_allow_html=True,
        )

    st.stop()
