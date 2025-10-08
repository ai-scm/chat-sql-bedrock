import os
import json
import pandas as pd
import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
API_HOST = os.getenv("API_HOST", "http://127.0.0.1:8000")

st.set_page_config(page_title="Chat SQL (Bedrock)", layout="centered")
st.title("🧪 Chat SQL con LangChain + Bedrock")

with st.sidebar:
    st.markdown("### Configuración")
    API_HOST = st.text_input("API Host", API_HOST)
    st.caption("Ej: http://127.0.0.1:8000")

    st.markdown("---")
    st.markdown("### Datos (CSV)")
    uploaded = st.file_uploader("Subir CSV para regenerar la base", type=["csv"])
    if st.button("Cargar CSV en el backend", type="secondary", disabled=(uploaded is None)):
        try:
            files = {"file": (uploaded.name, uploaded.getvalue(), "text/csv")}
            r = requests.post(f"{API_HOST}/upload_csv", files=files, timeout=180)
            r.raise_for_status()
            st.success("CSV cargado y base regenerada ✅")
        except Exception as e:
            st.error(f"Error subiendo CSV: {e}")

    if st.button("Ver esquema y preview", type="secondary"):
        try:
            info = requests.get(f"{API_HOST}/schema", timeout=30).json()
            st.markdown("**Tabla:** " + info.get("table", "ventas"))
            st.markdown("**Esquema (texto):**")
            st.code(info.get("table_info", "")[:4000])
            prev = info.get("preview", [])
            if prev:
                import pandas as pd
                st.markdown("**Preview (10 filas):**")
                st.dataframe(pd.DataFrame(prev), use_container_width=True)
            else:
                st.info("Sin preview disponible.")
        except Exception as e:
            st.error(f"No se pudo obtener el esquema: {e}")


if "history" not in st.session_state:
    st.session_state["history"] = []

question = st.text_input("Haz preguntas en lenguaje natural sobre tus datos, como “¿Qué sede vendió más este mes?” o “Muéstrame los ingresos por vendedor en un gráfico de pastel”. El asistente interpreta tu intención, genera la consulta SQL y muestra los resultados automáticamente. Puedes solicitar la información en formato tabla, gráfico (barras, líneas o pastel) o descargarla como CSV o Excel. Además, desde el menú lateral puedes cambiar la base de datos para analizar tus propios conjuntos de datos de forma rápida y visual.")
send = st.button("Consultar", type="primary")

def ask_backend(q: str):
    url = f"{API_HOST}/chat"
    r = requests.post(url, json={"question": q}, timeout=180)
    r.raise_for_status()
    return r.json()

if send and question.strip():
    try:
        resp = ask_backend(question.strip())
        st.session_state["history"].append(resp)
    except Exception as e:
        st.error(f"Error consultando el backend: {e}")

for i, item in enumerate(reversed(st.session_state["history"])):
    idx = len(st.session_state["history"]) - i
    with st.expander(f"Respuesta #{idx}", expanded=(i==0)):
        answer = item.get("answer","")
        sql = item.get("sql","")
        fmt = item.get("format")
        artifact_url = item.get("artifact_url")
        chart_type = item.get("chart_type")
        file_type = item.get("file_type")
        rows_preview = item.get("rows_preview", [])
        rows_full = item.get("rows")

        st.markdown("**Respuesta (NL):**")
        st.write(answer)

        st.markdown("**SQL generado:**")
        st.code(sql, language="sql")

        if fmt is None:
            if rows_preview:
                st.markdown("**Vista previa (hasta 10 filas):**")
                st.dataframe(pd.DataFrame(rows_preview), use_container_width=True)
        elif fmt == "table":
            data = rows_full if rows_full is not None else rows_preview
            st.markdown("**Tabla solicitada:**")
            if data:
                st.dataframe(pd.DataFrame(data), use_container_width=True)
            else:
                st.info("Sin filas.")
        elif fmt == "chart":
            st.markdown(f"**Gráfico solicitado** ({chart_type or 'bar'}):")
            if artifact_url:
                img_url = f"{API_HOST}{artifact_url}"
                st.image(img_url, caption=img_url, use_column_width=True)
                st.write(img_url)
            else:
                st.info("No se pudo generar el gráfico.")
        elif fmt == "file":
            st.markdown(f"**Archivo solicitado** ({file_type or 'csv'}):")
            if artifact_url:
                file_url = f"{API_HOST}{artifact_url}"
                st.success(f"Descarga lista: {file_url}")
                st.write(file_url)
            else:
                st.info("No se pudo generar el archivo.")

        if rows_preview and fmt != "table":
            st.markdown("**Vista previa (hasta 10 filas):**")
            st.dataframe(pd.DataFrame(rows_preview), use_container_width=True)

st.markdown("---")
st.caption("Backend: uvicorn app.main:app --reload --port 8000  |  Frontend: streamlit run streamlit_app.py")
