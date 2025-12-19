import re
import subprocess
import psycopg2

from qgis.core import (
    QgsProcessingAlgorithm,
    QgsProcessingParameterVectorLayer,
    QgsProcessingParameterString,
    QgsProcessingOutputString,
    QgsProcessingException,
    QgsDataSourceUri,
    QgsVectorLayer,
    QgsProject
)

def clean_sql(sql: str) -> str:
    sql = (sql or "").strip()


    if sql.startswith("```"):

        sql = re.sub(r"^```\w*\s*", "", sql, flags=re.IGNORECASE)

        sql = re.sub(r"```\s*$", "", sql).strip()


    sql = re.sub(r";\s*$", "", sql.strip())

    return sql

def extract_first_select(sql: str) -> str:
    """
    If the model outputs extra text, try to extract the first SELECT ... block.
    Returns SQL WITHOUT a trailing semicolon (QGIS/URI subquery requirement).
    """
    sql = (sql or "").strip()


    m = re.search(r"(select\b[\s\S]*?)(?:;\s*$|;\s*\n|$)", sql, flags=re.IGNORECASE)
    out = m.group(1).strip() if m else sql.strip()


    out = re.sub(r";\s*$", "", out)
    return out

def ensure_key_and_geom(sql: str, key_col: str, geom_col: str = "geom") -> str:
    """
    Ensure:
      - SQL starts with SELECT
      - key_col and geom_col are present in SELECT list (no duplicates)
    We don't rely on column order guesses; we just guarantee presence.
    """
    sql = extract_first_select(sql)

    if not re.match(r"^\s*select\s", sql, flags=re.IGNORECASE):
        raise QgsProcessingException("LLM did not return a SQL SELECT statement")


    lowered = sql.lower()
    need_key = key_col and (re.search(rf"\b{re.escape(key_col.lower())}\b", lowered) is None)
    need_geom = (re.search(rf"\b{re.escape(geom_col.lower())}\b", lowered) is None)

    if need_key or need_geom:
        prefix_parts = []
        if need_key:
            prefix_parts.append(key_col)
        if need_geom:
            prefix_parts.append(geom_col)


        sql = re.sub(
            r"^\s*select\s+",
            "SELECT " + ", ".join(prefix_parts) + ", ",
            sql,
            flags=re.IGNORECASE
        )

    return sql

def wrap_for_qgis_layer(sql: str) -> str:
    """
    Fixes QGIS/Postgres query-layer pitfalls:
      - remove trailing ';'
      - wrap with SELECT * FROM (<sql>) AS q (gives a proper subquery alias)
      - when using this as a layer source, schema MUST be empty ("") to avoid:
            table="public"."(SELECT ...)"  (invalid)
    """
    sql = (sql or "").strip()
    sql = re.sub(r";\s*$", "", sql)

    if not re.match(r"^\s*select\b", sql, flags=re.IGNORECASE):
        raise QgsProcessingException("LLM did not return a SQL SELECT statement")

    return f"SELECT * FROM ({sql}) AS q"




class NL2SQL(QgsProcessingAlgorithm):

    LAYER = "LAYER"
    QUESTION = "QUESTION"
    SQL_OUT = "SQL"


    import os
    import sys


    VENV_PY = sys.executable

    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    GEMINI_SCRIPT = os.path.join(BASE_DIR, "connect.py")



    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterVectorLayer(
                self.LAYER,
                "Choose a PostGIS Layer"
            )
        )

        self.addParameter(
            QgsProcessingParameterString(
                self.QUESTION,
                "Ask a natural language question",
                defaultValue="only show the highest priority grids"
            )
        )

        self.addOutput(
            QgsProcessingOutputString(
                self.SQL_OUT,
                "Generated SQL"
            )
        )

    def processAlgorithm(self, parameters, context, feedback):

        layer = self.parameterAsVectorLayer(parameters, self.LAYER, context)
        if layer is None:
            raise QgsProcessingException("Layer could not be resolved")

        base_uri = QgsDataSourceUri(layer.dataProvider().dataSourceUri())

        schema = base_uri.schema()
        table = base_uri.table()
        key_column = base_uri.keyColumn() or "tid"      # fallback
        geom_column = base_uri.geometryColumn() or "geom"

        conn = psycopg2.connect(
            dbname=base_uri.database(),
            user="postgres",
            password="Discovery1",
            host=base_uri.host(),
            port=base_uri.port()
        )

        cur = conn.cursor()
        cur.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = %s
              AND table_name = %s
            ORDER BY ordinal_position;
            """,
            (schema, table)
        )
        columns = [r[0] for r in cur.fetchall()]
        conn.close()

        column_list = ", ".join(columns)

        question = self.parameterAsString(parameters, self.QUESTION, context)

        prompt = f"""
You are a PostGIS SQL compiler.

CRITICAL RULES (MUST FOLLOW):
- Output EXACTLY ONE SQL statement and nothing else
- Output ONLY a valid SQL SELECT statement
- The FIRST non-whitespace character must be 'S' in SELECT
- Do NOT explain, do NOT acknowledge, do NOT repeat instructions
- Always include geometry column: {geom_column}
- Always include primary key column: {key_column}
- Always include LIMIT 10
- Use ONLY these columns: {column_list}
- Fully qualify the table name as {schema}.{table}

Question:
{question}

OUTPUT:
""".strip()

        p = subprocess.run(
            [self.VENV_PY, self.GEMINI_SCRIPT],
            input=prompt,
            text=True,
            capture_output=True,
            timeout=60
        )

        if p.returncode != 0:
            raise QgsProcessingException(p.stderr)

        raw = p.stdout
        sql = clean_sql(raw)

 
        sql = extract_first_select(sql)

        sql = ensure_key_and_geom(sql, key_column, geom_column)
        sql = re.sub(r";\s*$", "", sql).strip()  # QGIS subquery must not end with ';'

        if not re.match(r"^\s*select\s", sql, flags=re.IGNORECASE):
            feedback.pushInfo("Raw Gemini output:")
            feedback.pushInfo(raw)
            raise QgsProcessingException("Only SELECT queries are allowed")

        feedback.pushInfo("Generated SQL:")
        feedback.pushInfo(sql)

        exec_uri = QgsDataSourceUri()
        exec_uri.setConnection(
            base_uri.host(),
            base_uri.port(),
            base_uri.database(),
            "postgres",
            "Discovery1"
        )

        load_sql = wrap_for_qgis_layer(sql)

        exec_uri.setDataSource(
            "",                          
            f"({load_sql})",             
            geom_column,                 
            "",                          
            key_column                   
        )

        result_layer = QgsVectorLayer(
            exec_uri.uri(),
            f"NL Result – {table}",
            "postgres"
        )

        if not result_layer.isValid():
            feedback.pushInfo("DEBUG URI:")
            feedback.pushInfo(exec_uri.uri())
            raise QgsProcessingException("Failed to load SQL result as layer")

        QgsProject.instance().addMapLayer(result_layer)

        return {self.SQL_OUT: sql}

    def name(self):
        return "nl2sql"

    def displayName(self):
        return "NL → SQL (PostGIS)"

    def group(self):
        return "AI Tools"

    def groupId(self):
        return "aitools"

    def createInstance(self):
        return NL2SQL()
