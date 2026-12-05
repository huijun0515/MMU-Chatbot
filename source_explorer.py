"""
Sources — verify any answer against the real document page.

- A reader panel at the top shows the ACTUAL PDF page (passage highlighted when
  we know it) with previous/next, jump-to-page, download and close. It keeps its
  state while the user searches or flips pages.
- Search is hybrid (meaning + keywords) over all documents or one; each hit has an
  "Open page" button that loads it into the reader.
- With no search, the page is a library of the indexed documents.
- Deep links: a chat citation hands over session_state["source_focus"]
  ({doc, page, passage}); ?doc=<file>&page=<n> in the URL does the same.
"""

import html
import re
import os

import streamlit as st

from core.config import DATA_DIR
from core.doc_search import search_documents, snippet_around
from core.retrieval import Bm25Index
from core.logging_setup import logger
from core.vector_store import get_vector_db
from ui.layout import page_footer, page_header

try:
    import pymupdf
    HAS_FITZ = True
except ImportError:
    HAS_FITZ = False


# ── PDF helpers ───────────────────────────────────────────────────────────
def _list_pdf_files():
    if not os.path.isdir(DATA_DIR):
        return []
    return sorted(f for f in os.listdir(DATA_DIR) if f.lower().endswith(".pdf"))


@st.cache_data(show_spinner=False)
def _page_count(path, mtime):
    if not HAS_FITZ:
        return None
    try:
        return pymupdf.open(path).page_count
    except Exception:
        logger.exception("Could not open %s", path)
        return None


def _highlight_lines(passage):
    """The lines of a retrieved chunk worth searching for on the page: long enough
    to be unambiguous, short enough for search_for to match a single text line."""
    out = []
    for line in (passage or "").splitlines():
        line = " ".join(line.split())
        if len(line) >= 12:
            out.append(line[:90])
    return out[:40]


@st.cache_data(show_spinner=False)
def _render_page(path, mtime, page_index, passage, dpi=130):
    """PNG bytes of one page, with the passage highlighted. Returns (png, n_highlights)."""
    if not HAS_FITZ:
        return None, 0
    try:
        doc = pymupdf.open(path)
        page_index = max(0, min(page_index, doc.page_count - 1))
        page = doc[page_index]
        hits = 0
        for line in _highlight_lines(passage):
            for rect in page.search_for(line):
                page.add_highlight_annot(rect)
                hits += 1
        return page.get_pixmap(dpi=dpi).tobytes("png"), hits
    except Exception:
        logger.exception("Could not render page %s of %s", page_index, path)
        return None, 0


def _show_page(path, page_index, passage=None):
    png, hits = _render_page(path, os.path.getmtime(path), page_index, passage or "")
    if png is None:
        st.info("Preview unavailable for this page. You can download the PDF below.")
        return
    if passage and hits == 0:
        st.caption("The exact passage could not be located on the page image (text layout differs); "
                   "the page itself is shown.")
    st.image(png, width="stretch")


def _download(path, key):
    try:
        with open(path, "rb") as fh:
            st.download_button("Download full PDF", fh.read(), file_name=os.path.basename(path),
                               mime="application/pdf", key=key, icon=":material/download:")
    except OSError:
        logger.exception("Could not read %s for download", path)


# ── state ─────────────────────────────────────────────────────────────────
TOPICS = ["Graduation requirements", "Exam rules", "Course withdrawal", "Scholarship eligibility",
          "Academic calendar", "Library opening hours", "Fees and refunds"]


def _pretty(name):
    return name[:-4] if name.lower().endswith(".pdf") else name


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _open(doc, page=1, passage=""):
    st.session_state["src_view"] = {"doc": doc, "page": int(page), "passage": passage or ""}


def _take_focus(files):
    """Open the reader from a chat citation (session) or from ?doc=&page= (URL), once."""
    focus = st.session_state.pop("source_focus", None)
    if not focus and st.query_params.get("doc"):
        try:
            page = int(st.query_params.get("page", 1))
        except ValueError:
            page = 1
        focus = {"doc": st.query_params.get("doc"), "page": page, "passage": ""}
        st.query_params.clear()  # consumed: closing the reader must not re-open it
    if focus and focus.get("doc") in files:
        _open(focus["doc"], focus.get("page") or 1, focus.get("passage"))


@st.cache_resource(show_spinner=False)
def _keyword_index():
    return Bm25Index(get_vector_db())


# ── reader ────────────────────────────────────────────────────────────────
@st.fragment
def _reader():
    view = st.session_state.get("src_view")
    if not view:
        return
    path = os.path.join(DATA_DIR, view["doc"])
    if not os.path.exists(path):
        st.warning(f"'{view['doc']}' is no longer on disk.")
        st.session_state.pop("src_view", None)
        return
    n_pages = _page_count(path, os.path.getmtime(path)) or 1
    page = max(1, min(view["page"], n_pages))
    key = _pretty(view["doc"])

    with st.container(border=True, key="src_reader"):
        top, close = st.columns([6, 1], vertical_alignment="center")
        top.markdown(f"<div class='rd-title'>{html.escape(_pretty(view['doc']))}</div>"
                     f"<div class='muted'>Page {page} of {n_pages}</div>", unsafe_allow_html=True)
        if close.button("Close", icon=":material/close:", key="src_close", width="stretch"):
            st.session_state.pop("src_view", None)
            st.rerun()

        prev_col, jump_col, next_col, dl_col = st.columns([1, 1.2, 1, 1.6], vertical_alignment="bottom")
        if prev_col.button("Previous", icon=":material/chevron_left:", disabled=page <= 1,
                           key="src_prev", width="stretch"):
            view.update(page=page - 1, passage="")
            st.rerun(scope="fragment")
        if next_col.button("Next", icon=":material/chevron_right:", icon_position="right", disabled=page >= n_pages,
                           key="src_next", width="stretch"):
            view.update(page=page + 1, passage="")
            st.rerun(scope="fragment")
        jumped = jump_col.number_input("Go to page", min_value=1, max_value=n_pages, value=page, step=1,
                                       key=f"src_jump_{key}_{page}", label_visibility="collapsed")
        if int(jumped) != page:
            view.update(page=int(jumped), passage="")
            st.rerun(scope="fragment")
        with dl_col:
            _download(path, "dl_reader")

        if view.get("passage"):
            st.markdown("<div class='muted'>Cited passage</div>"
                        f"<div class='snippet'>{html.escape(view['passage'][:600])}"
                        f"{'…' if len(view['passage']) > 600 else ''}</div>", unsafe_allow_html=True)
        _show_page(path, page - 1, view.get("passage"))


# ── page ──────────────────────────────────────────────────────────────────
def _hit_card(hit, query, n):
    with st.container(border=True, key=f"src_hit_{n}"):
        left, right = st.columns([5, 1.3], vertical_alignment="center")
        left.markdown(
            f"<span class='chip'>📄 {html.escape(_pretty(hit['doc']))}</span><span class='chip'>Page {hit['page']}</span>"
            f"<div class='snippet'>{_mark(snippet_around(hit['passage'], query), query)}</div>", unsafe_allow_html=True)
        if right.button("Open page", key=f"src_open_{n}", icon=":material/open_in_new:", width="stretch"):
            _open(hit["doc"], hit["page"], hit["passage"])
            st.rerun()


def _mark(text, query):
    """HTML-escape `text`, then wrap the query's words in <mark>."""
    out = html.escape(text)
    for word in sorted({w for w in re.findall(r"\w{3,}", query.lower())}, key=len, reverse=True):
        out = re.sub(f"(?i)\\b({re.escape(html.escape(word))})", r"<mark>\1</mark>", out)
    return out


def _library(files):
    st.markdown("<div class='try-label'>Documents in the knowledge base</div>", unsafe_allow_html=True)
    cols = st.columns(2)
    for i, f in enumerate(files):
        path = os.path.join(DATA_DIR, f)
        n_pages = _page_count(path, os.path.getmtime(path)) or 0
        with cols[i % 2].container(border=True, key=f"src_doc_{i}"):
            st.markdown(f"<div class='doc-name'>📄 {html.escape(_pretty(f))}</div>"
                        f"<div class='muted'>{_plural(n_pages, 'page') if n_pages else 'PDF'}</div>", unsafe_allow_html=True)
            if st.button("Open", key=f"src_lib_{i}", icon=":material/menu_book:", width="stretch"):
                _open(f, 1)
                st.rerun()


def render_source_explorer_page():
    page_header("Sources", "Search the official documents and check every answer against its exact page.",
                eyebrow="Knowledge base")
    files = _list_pdf_files()
    if not files:
        st.info("No source documents indexed yet. An admin can add PDFs from the Admin panel.")
        page_footer()
        return

    _take_focus(files)
    _reader()

    c1, c2 = st.columns([2.2, 1])
    query = c1.text_input("Search", key="src_query", placeholder="Search the documents, e.g. retaking a failed subject",
                          icon=":material/search:", label_visibility="collapsed").strip()
    doc_filter = c2.selectbox("Document", ["All documents"] + files, key="src_doc",
                              format_func=_pretty, label_visibility="collapsed")

    if not query:
        st.markdown("<div class='try-label'>Popular topics</div>", unsafe_allow_html=True)
        topic = st.pills("Topics", TOPICS, key="src_topic", label_visibility="collapsed")
        if topic:
            st.session_state["src_query"] = topic
            st.session_state["src_topic"] = None
            st.rerun()
        _library([doc_filter] if doc_filter != "All documents" else files)
        page_footer()
        return

    try:
        with st.spinner("Searching…"):
            hits = search_documents(get_vector_db(), _keyword_index(), query,
                                    None if doc_filter == "All documents" else doc_filter)
    except Exception:
        logger.exception("Source search failed")
        st.error("Search is unavailable right now. Please try again in a moment.")
        hits = []
    if not hits:
        st.markdown("<div class='empty'>No matching pages. Try other wording, or search all documents.</div>",
                    unsafe_allow_html=True)
    else:
        st.caption(f"{_plural(len(hits), 'page')} found")
        for n, hit in enumerate(hits):
            _hit_card(hit, query, n)
    page_footer()
