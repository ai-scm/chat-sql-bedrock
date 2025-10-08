import os
import json
import re
import traceback
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi import UploadFile, File
from pydantic import BaseModel
from typing import List, Dict, Any, Optional

import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from langchain_aws import ChatBedrock
from langchain_community.utilities import SQLDatabase
from langchain.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser

from app.utils.db_utils import csv_to_sqlite

# --- Config ---
load_dotenv()
CSV_PATH = os.getenv("CSV_PATH", "app/data/ventas.csv")
DB_PATH = os.getenv("DB_PATH", "app/data/ventas.db")
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
BEDROCK_MODEL_ID = os.getenv("BEDROCK_MODEL_ID")
ALLOWED_TABLES = set([t.strip() for t in os.getenv("ALLOWED_TABLES", "").split(",") if t.strip()])
MAX_ROWS = int(os.getenv("MAX_ROWS", "200"))
EXPORT_DIR = Path("app/data/exports")
EXPORT_DIR.mkdir(parents=True, exist_ok=True)

# --- Crear BD SQLite desde el CSV ---
csv_to_sqlite(CSV_PATH, DB_PATH)

# --- Conexión BD ---
db_uri = f"sqlite:///{DB_PATH}"
db = SQLDatabase.from_uri(db_uri)

# --- LLM Bedrock ---
llm = None
if BEDROCK_MODEL_ID:
    llm = ChatBedrock(
        model_id=BEDROCK_MODEL_ID,
        region_name=AWS_REGION,
        model_kwargs={"temperature": 0, "top_p": 0.9},
    )

# --- Seguridad ---
SQL_BLOCKLIST = ["DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "CREATE"]
def sanitize_sql(sql: str) -> str:
    upper = sql.upper()
    for word in SQL_BLOCKLIST:
        if word in upper:
            raise ValueError(f"Comando SQL no permitido: {word}")
    if "LIMIT" not in upper:
        sql = sql.rstrip(" ;") + f" LIMIT {MAX_ROWS}"
    return sql

def enforce_allowlist(sql: str) -> None:
    if not ALLOWED_TABLES:
        return
    found = {t.split(".")[-1] for t in re.findall(r"(?:FROM|JOIN)\\s+([a-zA-Z0-9_\\.]+)", sql, re.IGNORECASE)}
    if any(t not in ALLOWED_TABLES for t in found):
        raise ValueError(f"Tabla(s) fuera de la lista blanca: {', '.join(sorted(found))}")

# --- Prompts ---
sql_prompt = ChatPromptTemplate.from_messages([
    ("system", """Eres un asistente que escribe consultas SQL correctas para responder una pregunta.
- Usa SOLO tablas/columnas existentes en el esquema.
- No uses DDL/DML (CREATE/INSERT/UPDATE/DELETE/ALTER...).
- Devuelve SOLO la consulta SQL, sin explicaciones ni bloques ```.
- La tabla 'ventas' NO tiene la columna 'precio_total'. Si necesitas ingresos/importe, usa (cantidad * precio) y asígnale un alias, p. ej. SUM(cantidad*precio) AS ingresos.
"""),
    ("human", """Esquema de la base de datos:
{table_info}

Pregunta del usuario:
{question}

Escribe una única consulta SQL que responda la pregunta."""),
])

nl_prompt = ChatPromptTemplate.from_messages([
    ("system", """Eres un analista. Redacta una respuesta breve y clara en español a partir de una tabla de resultados.
- Si la pregunta pide 'quién' o 'cuál', da el top 1 y, si aporta valor, menciona hasta top 3.
- Si no hay filas, indícalo con claridad.
"""),
    ("human", """Pregunta original: {question}

Consulta SQL ejecutada:
{sql}

Primeras filas (JSON, truncado a {max_rows}):
{rows_json}

Escribe la respuesta para un usuario de negocio:"""),
])

def detect_output_intent(question: str) -> Dict[str, Optional[str]]:
    q = question.lower()
    intent = {"format": None, "chart_type": None, "file_type": None}
    if " excel" in q or "xlsx" in q:
        intent["format"] = "file"; intent["file_type"] = "xlsx"; return intent
    if " csv" in q or "guardar en csv" in q or "archivo csv" in q:
        intent["format"] = "file"; intent["file_type"] = "csv"; return intent
    if any(k in q for k in ["gráfico","grafico","chart","visualización","visualizacion"]):
        intent["format"] = "chart"
        if "barras" in q or "bar" in q: intent["chart_type"] = "bar"
        elif "línea" in q or "linea" in q or "line" in q: intent["chart_type"] = "line"
        elif "pastel" in q or "pie" in q: intent["chart_type"] = "pie"
        else: intent["chart_type"] = "bar"
        return intent
    if any(k in q for k in ["tabla","table","muestrame en tabla","muéstrame en tabla"]):
        intent["format"] = "table"; return intent
    return intent

def df_to_file(df: pd.DataFrame, file_type: str) -> str:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    if file_type == "csv":
        fname = EXPORT_DIR / f"resultado_{ts}.csv"
        df.to_csv(fname, index=False, encoding="utf-8-sig")
    elif file_type == "xlsx":
        fname = EXPORT_DIR / f"resultado_{ts}.xlsx"
        df.to_excel(fname, index=False, sheet_name="resultado")
    else:
        raise ValueError("Tipo de archivo no soportado")
    return f"/exports/{fname.name}"

def df_to_chart(df: pd.DataFrame, chart_type: str) -> str:
    if df.empty or df.shape[1] < 2:
        raise ValueError("No hay suficientes columnas para graficar.")
    cols = list(df.columns)
    x_col = cols[0]
    y_col = None
    for c in reversed(cols):
        if pd.api.types.is_numeric_dtype(df[c]):
            y_col = c; break
    if y_col is None:
        raise ValueError("No se encontró columna numérica para graficar.")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = EXPORT_DIR / f"chart_{ts}.png"
    plt.figure(figsize=(8,4.5))
    if chart_type == "bar":
        plt.bar(df[x_col].astype(str), df[y_col])
        # Mostrar los valores completos arriba de cada barra
        for i, val in enumerate(df[y_col]):
            plt.text(i, val, f"{val:,.0f}", ha="center", va="bottom", fontsize=8)
    elif chart_type == "line":
        plt.plot(df[x_col].astype(str), df[y_col])
    elif chart_type == "pie":
        dfx = df[[x_col, y_col]].head(10)
        plt.pie(dfx[y_col], labels=dfx[x_col].astype(str), autopct="%1.1f%%")
    else:
        plt.bar(df[x_col].astype(str), df[y_col])
    plt.title(f"{y_col} por {x_col}")
    plt.tight_layout()
    plt.xticks(rotation=45, ha="right")
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close()
    return f"/exports/{out_path.name}"

app = FastAPI(title="Chat SQL con LangChain y Bedrock (salidas dinámicas)")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.mount("/exports", StaticFiles(directory=str(EXPORT_DIR)), name="exports")

@app.get("/")
def root():
    return {"status":"ok","message":"Servidor en ejecución","docs":"/docs","endpoints":{"health":"/health","chat":"/chat (POST)","exports":"/exports/*"}}

@app.get("/health")
def health():
    try:
        _ = db.get_table_info()
        return {"status":"healthy"}
    except Exception as e:
        return {"status":"degraded","detail":str(e)}

@app.get("/schema")
def schema():
    try:
        info = db.get_table_info()
        # pequeño preview con pandas
        import pandas as pd
        preview = pd.read_sql_query("SELECT * FROM ventas LIMIT 10", db._engine).to_dict(orient="records")
        return {"table": "ventas", "table_info": info, "preview": preview}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error leyendo esquema: {e}")





class ChatRequest(BaseModel):
    question: str

class ChatResponse(BaseModel):
    sql: str
    rows_preview: List[Dict[str, Any]]
    answer: str
    format: Optional[str] = None
    artifact_url: Optional[str] = None
    chart_type: Optional[str] = None
    file_type: Optional[str] = None
    rows: Optional[List[Dict[str, Any]]] = None

def run_pipeline(question: str) -> Dict[str, Any]:
    table_info = db.get_table_info()
    if llm is None:
        raise HTTPException(status_code=400, detail="Bedrock no configurado. Revisa AWS_REGION/BEDROCK_MODEL_ID/credenciales.")
    try:
        raw_sql = (sql_prompt | llm | StrOutputParser()).invoke({"table_info": table_info, "question": question})
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error al invocar Bedrock: {e}")
    sql = str(raw_sql).strip().strip("`").replace("sql\\n","").replace("SQL\\n","").strip()
    sql = sanitize_sql(sql); enforce_allowlist(sql)
    try:
        df = pd.read_sql_query(sql, db._engine)
    except Exception as e:
        tb = traceback.format_exc()
        raise HTTPException(status_code=400, detail=f"Error al ejecutar SQL: {e}\\n{tb}")
    for col in df.columns:
        df[col] = pd.to_numeric(df[col], errors="ignore")
    rows_list = df.to_dict(orient="records")
    rows_json = json.dumps(rows_list[:MAX_ROWS], ensure_ascii=False, default=str)
    answer = (nl_prompt | llm | StrOutputParser()).invoke({"question": question, "sql": sql, "rows_json": rows_json, "max_rows": MAX_ROWS})
    result = {"sql": sql, "rows_preview": rows_list[:10], "answer": answer}
    intent = detect_output_intent(question)
    fmt = intent["format"]
    if not fmt: return result
    if df.empty:
        result.update({"format": fmt}); return result
    if fmt == "table":
        result.update({"format":"table","rows": rows_list[:MAX_ROWS]}); return result
    if fmt == "chart":
        url = df_to_chart(df, intent["chart_type"] or "bar")
        result.update({"format":"chart","chart_type":intent["chart_type"] or "bar","artifact_url": url}); return result
    if fmt == "file":
        url = df_to_file(df.iloc[:MAX_ROWS], intent["file_type"] or "csv")
        result.update({"format":"file","file_type":intent["file_type"] or "csv","artifact_url": url}); return result
    return result

@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    return run_pipeline(req.question)
@app.post("/upload_csv")
async def upload_csv(file: UploadFile = File(...)):
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Debes subir un archivo .csv")
    try:
        data_dir = Path(CSV_PATH).parent
        data_dir.mkdir(parents=True, exist_ok=True)
        new_csv_path = data_dir / "ventas.csv"  # sobrescribe el actual
        content = await file.read()
        new_csv_path.write_bytes(content)

        # Regenerar SQLite
        csv_to_sqlite(str(new_csv_path), DB_PATH)

        # Reabrir conexión SQLDatabase para que tome la nueva base
        global db
        db = SQLDatabase.from_uri(f"sqlite:///{DB_PATH}")

        return {"ok": True, "csv_path": str(new_csv_path), "db_path": DB_PATH}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"No se pudo cargar el CSV: {e}")
