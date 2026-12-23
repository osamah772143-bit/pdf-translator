"""واجهة الويب. التشغيل: streamlit run web_app.py"""
import os
import tempfile
import threading

import fitz
import streamlit as st

import pipeline

pipeline.DPI = 150  # لتوفير ذاكرة الخادم المجاني
MAX_PAGES = 10


@st.cache_resource
def job_lock():
    return threading.Lock()  # مهمة ترجمة واحدة في كل وقت


st.set_page_config(page_title="مترجم ملفات PDF", page_icon="📄")
st.markdown(
    "<style>.stMain { direction: rtl; text-align: right; }</style>",
    unsafe_allow_html=True,
)
st.title("ترجمة ملفات PDF الممسوحة")

uploaded = st.file_uploader("تحميل ملف PDF", type="pdf")
left, right = st.columns(2)
source = left.selectbox("لغة المصدر", list(pipeline.SOURCE_LANGS))
target = right.selectbox("لغة الهدف", list(pipeline.TARGET_LANGS))

# أي تغيير في الملف أو اللغات يلغي النتيجة السابقة
key = (uploaded.file_id, source, target) if uploaded else None
if st.session_state.get("key") != key:
    st.session_state.key = key
    st.session_state.result = None

if st.button("ابدأ الترجمة", type="primary", disabled=uploaded is None):
    with fitz.open(stream=uploaded.getvalue(), filetype="pdf") as doc:
        if doc.page_count > MAX_PAGES:
            st.error(f"الحد الأقصى {MAX_PAGES} صفحات. قسّم الملف ثم أعد المحاولة.")
            st.stop()
    lock = job_lock()
    if not lock.acquire(blocking=False):
        st.warning("الخادم يترجم ملفاً آخر الآن. حاول بعد دقائق.")
        st.stop()
    bar = st.progress(0.0)

    def report(value, text):
        bar.progress(min(value, 1.0), text=text)

    try:
        with tempfile.TemporaryDirectory() as workdir:
            input_path = os.path.join(workdir, "input.pdf")
            with open(input_path, "wb") as file:
                file.write(uploaded.getvalue())
            output, warning = pipeline.run(input_path, workdir, source, target, report)
            with open(output, "rb") as file:
                st.session_state.result = (file.read(), warning)
    except Exception as error:
        st.error(f"تعذرت الترجمة: {error}")
    finally:
        lock.release()

if st.session_state.result:
    data, warning = st.session_state.result
    if warning:
        st.warning(warning)
    name = os.path.splitext(uploaded.name)[0] + "_translated.pdf"
    st.download_button("تنزيل الملف المترجم", data, file_name=name, mime="application/pdf")
