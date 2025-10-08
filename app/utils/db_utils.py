import pandas as pd
import sqlite3
import os

def csv_to_sqlite(csv_path: str, db_path: str, table_name: str = "ventas"):
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"No se encontró el archivo: {csv_path}")
    df = pd.read_csv(csv_path)
    conn = sqlite3.connect(db_path)
    df.to_sql(table_name, conn, if_exists="replace", index=False)
    conn.close()
    print(f"Base SQLite creada en {db_path} con tabla '{table_name}' ({len(df)} filas).")
