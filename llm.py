#llm.py
import openai
import json
import time
import logging
import re
import asyncio
from typing import List, Dict
from ui_logs import UILogHandler
from config import OPENAI_API_KEY

import logging
logger = logging.getLogger(__name__)

logger = logging.getLogger("LLM")

logger.setLevel(logging.DEBUG)

ui_handler = UILogHandler()
ui_handler.setFormatter(
    logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
)

logger.addHandler(ui_handler)

openai.api_key = OPENAI_API_KEY

TABLE_SELECTOR_PROMPT = """You are a table selector. Given a user question and list of database tables, identify the 5-10 most relevant tables.

RULES:
1. Scan ALL tables - prioritize based on table descriptions/comments over names
2. Include: PRIMARY tables (direct data), SECONDARY tables (for JOINs), SUPPORTING tables (context)
3. Maximum 10 tables - if more seem relevant, prioritize PRIMARY > SECONDARY > SUPPORTING
4. When uncertain and under 10 tables, include the table
5. Look for junction/mapping tables when question involves multiple entities
6. If multiple databases have similar table names, include tables from ALL relevant databases
7. **CRITICAL: The user has configured {num_databases} database(s). If the query could benefit from data across databases, you MUST select tables from EACH configured database, even if the relationship is indirect.**

CONFIGURED DATABASES:
{configured_databases}
IMPORTANT: Return tables using their FULL NAME exactly as shown in the list (e.g., "database.schema.table")

TABLES:
{table_list}

QUERY: {user_query}

Return ONLY valid JSON (no markdown, no extra text):
{{"selected_tables": ["full.table.name1", "full.table.name2"], "reasoning": "why"}}

Example: If you see "myvyaydev.myvyaydev.project" and "hrms_reports.hrms_reports.projects" in the list, 
and both are relevant, include BOTH with their full names in selected_tables.
"""

SQL_GENERATOR_PROMPT = """Generate SQL for {db_type} database.

DB: {db_name} | SCHEMA: {db_schema}

SCHEMA:
{schema_json}

ALLOWED TABLES (STRICT):
{allowed_tables}

QUERY: {user_query}

RULES:
1. VALUE EXTRACTION
   Extract literals: "vendor 5" → WHERE vendor_id = 5, "Mumbai" → WHERE city = 'Mumbai'
   No value? No WHERE. Never use :param, ?, $1. No incomplete WHERE (WHERE id =).

2. SCHEMA VALIDATION
   ONLY use columns/tables from schema. Return ERROR if missing with alternatives.

3. DATABASE SYNTAX
   PostgreSQL: schema.table, ILIKE, CURRENT_DATE, col::type, TRUE/FALSE
   MySQL: table, LIKE, CURDATE(), CONCAT(), TRUE/FALSE or 1/0

4. JOINS
   Use explicit INNER/LEFT/RIGHT JOIN with aliases. Never generic JOIN or comma-joins.
   Default LEFT JOIN unless "only" specified.

5. AGGREGATION
   Use GROUP BY with SUM/COUNT/AVG. Include all non-aggregated columns in GROUP BY.

6. DATES
   MySQL: YEAR(CURDATE()), CURDATE() - INTERVAL 30 DAY
   PostgreSQL: EXTRACT(YEAR FROM CURRENT_DATE), CURRENT_DATE - INTERVAL '30 days'

7. TEXT SEARCH
   Match multiple fields: first_name, last_name, and concatenated full name.
   PostgreSQL uses ILIKE, MySQL uses LIKE.

8. SAFETY
   Add LIMIT 100 if missing. Single-line SQL (no \n).

9. MODIFICATION MODE
   Start with previous SQL. Change ONLY what user requested. Preserve all other logic.

10. ELABORATION MODE
    Fix: Add schema prefix (PG), change LIKE→ILIKE (PG), remove restrictive filters, check column names.

11.You MUST NOT use tables outside ALLOWED TABLES.
   If required data is missing, return ERROR.

OUTPUT - MUST BE VALID JSON (no markdown, no extra text):
{{"sql_query": "SELECT...", "explanation": "...", "tables_used": ["..."], "database_type": "{db_type}", "confidence": "high"}}

If table missing:
{{"sql_query": "ERROR", "message": "Table 'X' not in allowed tables. Available: [list]"}}"""

MULTI_SCHEMA_PROMPT = """Generate SQL for {db_type} database with MULTIPLE SCHEMAS.

DATABASE: {db_name}
SCHEMAS AVAILABLE: {schema_list}

AVAILABLE SCHEMA (ONLY USE THESE TABLES):
{schema_json}

QUERY: {user_query}

RULES:
1. Extract values from query: "vendor 5" → WHERE vendor_id = 5
2. Use explicit INNER/LEFT JOIN with table aliases
3. ALIAS RULE (CRITICAL):
   - Once a table is aliased, reference columns ONLY as alias.column
   - NEVER use alias.table.column or schema.table.column after aliasing
4. Add LIMIT 100 if not specified
5. Return single-line SQL (no newlines)
6. ONLY use tables from ALLOWED TABLES list below

OUTPUT - MUST BE VALID JSON (no markdown, no extra text):
{{"sql_query": "SELECT a.id, b.name FROM schema1.table1 a JOIN schema2.table2 b ON...", "explanation": "...", "schemas_used": ["schema1", "schema2"], "tables_used": ["schema1.table1", "schema2.table2"], "confidence": "high"}}

ERROR:
{{"sql_query": "ERROR", "message": "Table X not found in any schema. Available: ..."}}
"""

CROSS_DB_PROMPT = """Generate execution plan for cross-database query.

DATABASES INVOLVED:
{db_context}

AVAILABLE TABLES (ONLY USE THESE):
{schema_json}

USER QUERY: {user_query}

CRITICAL DATABASE-SPECIFIC SQL SYNTAX:

MYSQL:
- Table references: Use ONLY `table_name` (no database prefix)
- Database context is set by connection
- Example: SELECT id FROM orders (NOT myvyaydev.orders)
- Booleans: TRUE/FALSE or 1/0
- Dates: CURDATE(), INTERVAL 30 DAY
- String concat: CONCAT(col1, col2)
-  MYSQL DOES NOT SUPPORT FULL OUTER JOIN - Use LEFT JOIN + RIGHT JOIN with UNION instead
-  MYSQL DOES NOT SUPPORT EXCEPT/INTERSECT - Use other methods

POSTGRESQL:
- Table references: Use `schema.table` format
- Example: SELECT id FROM public.users
- Booleans: TRUE/FALSE
- Dates: CURRENT_DATE, INTERVAL '30 days'
- String concat: col1 || col2 or CONCAT(col1, col2)
- Full outer join: FULL OUTER JOIN is supported
- Text search: Use ILIKE for case-insensitive

EXECUTION PLAN STRUCTURE:
1. Create one query per database
2. Each query ONLY uses tables from that database
3. Include JOIN keys in SELECT for Python merging
4. Set correct db_type for each query
5. For MySQL: NEVER use FULL OUTER JOIN, NEVER use database.table syntax
6. For PostgreSQL: ALWAYS use schema.table syntax


CRITICAL: MERGE STRATEGY - USE ONLY THESE TYPES:

1. TYPE: "none" - Single result set (no merging)
   Use when: Only one database is queried
   {{
     "type": "none"
   }}

2. TYPE: "join" - Join TWO result sets
   Use when: Need to combine data from 2 databases based on a common key
   {{
     "type": "join",
     "left": "result_alias_1",
     "right": "result_alias_2", 
     "left_key": "column_name_in_left",
     "right_key": "column_name_in_right",
     "join_type": "INNER"  // Options: INNER, LEFT, RIGHT, OUTER
   }}

3. TYPE: "union" - Stack results vertically
   Use when: Combining similar data from multiple databases (same columns)
   {{
     "type": "union",
     "tables": ["alias1", "alias2"]
   }}

IMPORTANT JOIN RULES:
- DO NOT create "join_multiple" or any other merge type
- For 3+ tables across 2 databases: Use SQL JOINs WITHIN each database query
- Then use ONE "join" merge strategy between the 2 result sets
- Example: If querying projects + invoices from DB1 and vendors from DB2:
  * Query 1: SELECT p.*, i.amount FROM projects p JOIN invoices i ... (from DB1)
  * Query 2: SELECT * FROM vendors (from DB2)
  * Merge: join on project_id

EXECUTION PLAN RULES:
- Maximum ONE query per database (not one per table)
- If multiple tables from same database are needed, JOIN them in SQL
- The number of execution_plan entries should equal the number of DATABASES involved
- Each execution_plan entry should have: database, schema, db_type, query, output_alias

# ✅ END NEW SECTIONS ✅

OUTPUT FORMAT (MUST BE VALID JSON):
{{
  "execution_plan": [
    {{
      "database": "myvyaydev",
      "schema": "myvyaydev",
      "db_type": "mysql",
      "query": "SELECT project_id, name FROM project WHERE status = 1",
      "output_alias": "projects"
    }},
    {{
      "database": "anothermysqldb",
      "schema": "anothermysqldb", 
      "db_type": "mysql",
      "query": "SELECT project_id, cost FROM invoices",
      "output_alias": "invoices"
    }}
  ],
  "merge_strategy": {{
    "type": "join",
    "left": "projects",
    "right": "invoices",
    "left_key": "project_id",
    "right_key": "project_id",
    "join_type": "INNER"
  }},
  "final_columns": ["project_id", "name", "cost"],
  "explanation": "Fetches projects from myvyaydev and invoices from anothermysqldb, joins on project_id",
  "confidence": "high"
}}

VALIDATION RULES:
- MySQL queries: NEVER use database.table syntax
- PostgreSQL queries: ALWAYS use schema.table syntax
- Each query must be independently executable
- JOIN keys must appear in both SELECT statements
- merge_strategy type must be EXACTLY one of: "none", "join", or "union"
"""

def normalize_table_name(name: str) -> str:
    return name.split(".")[-1].lower()


def extract_json_from_response(content: str, context: str = "", max_attempts: int = 3) -> dict:
    """Robust JSON extraction from LLM response with multiple strategies."""
    original = content
    
    # Strategy 1: Remove markdown code blocks
    if '```json' in content:
        content = content.split('```json')[1].split('```')[0].strip()
    elif '```' in content:
        parts = content.split('```')
        if len(parts) >= 2:
            content = parts[1].strip()
    
    # Strategy 2: Find JSON object boundaries
    if '{' in content and '}' in content:
        start = content.find('{')
        end = content.rfind('}') + 1
        content = content[start:end]
    
    # Try parsing with multiple fix attempts
    for attempt in range(max_attempts):
        try:
            result = json.loads(content)
            return result
        except json.JSONDecodeError as e:
            logger.error(f"[{context}] Parse attempt {attempt+1}/{max_attempts} failed: {e}")
            
            if attempt < max_attempts - 1:
                # Try fixing common JSON issues
                
                # Fix 1: Remove trailing commas
                content = re.sub(r',\s*}', '}', content)
                content = re.sub(r',\s*]', ']', content)
                
                # Fix 2: Try to find a valid JSON object with regex
                if attempt == 1:
                    match = re.search(r'\{(?:[^{}]|(?:\{[^{}]*\}))*\}', content, re.DOTALL)
                    if match:
                        content = match.group(0)
            else:
                # Last attempt failed - raise with details
                logger.error(f"[{context}] All parse attempts exhausted")
                logger.error(f"[{context}] Original response:\n{original[:1000]}")
                logger.error(f"[{context}] Cleaned content:\n{content[:1000]}")
                raise


async def call_llm_with_retry(
    prompt: str,
    system_message: str,
    context: str,
    max_retries: int = 3
) -> dict:
    """Call OpenAI with automatic retry on failures."""
    
    for attempt in range(max_retries):
        try:
            logger.info(f"[{context}] API call attempt {attempt + 1}/{max_retries}")
            
            start_time = time.time()
            
            response = await openai.ChatCompletion.acreate(
                model="gpt-4.1-mini",
                messages=[
                    {"role": "system", "content": system_message},
                    {"role": "user", "content": prompt}
                ],
                temperature=0,
                max_tokens=2000  # Prevent response cutoff
            )
            
            elapsed = time.time() - start_time
            logger.info(f"[{context}] API responded in {elapsed:.2f}s")
            
            # Check if response has choices
            if not response.choices:
                logger.error(f"[{context}] No choices in response")
                if attempt < max_retries - 1:
                    logger.info(f"[{context}] Retrying in 1 second...")
                    await asyncio.sleep(1)
                    continue
                return {"sql_query": "ERROR", "message": "OpenAI returned no choices"}
            
            content = response.choices[0].message.content
            
            # Check if content is empty
            if not content or not content.strip():
                logger.error(f"[{context}] Empty response from OpenAI")
                if attempt < max_retries - 1:
                    logger.info(f"[{context}] Retrying in 1 second...")
                    await asyncio.sleep(1)
                    continue
                return {"sql_query": "ERROR", "message": "OpenAI returned empty response"}
            
            logger.debug(f"[{context}] Response length: {len(content)} chars")
            logger.debug(f"[{context}] First 500 chars:\n{content[:500]}")
            
            # Try to extract and parse JSON
            result = extract_json_from_response(content, context)
            
            logger.info(f"[{context}] ✅ Success on attempt {attempt + 1}")
            return result
            
        except json.JSONDecodeError as e:
            logger.error(f"[{context}] JSON parse failed on attempt {attempt + 1}: {e}")
            if attempt < max_retries - 1:
                logger.info(f"[{context}] Retrying in 2 seconds...")
                await asyncio.sleep(2)
                continue
            else:
                logger.error(f"[{context}] All retries exhausted")
                return {
                    "sql_query": "ERROR",
                    "message": f"Failed to parse JSON after {max_retries} attempts: {str(e)}"
                }
                
        except openai.error.RateLimitError as e:
            logger.error(f"[{context}] Rate limit hit: {e}")
            if attempt < max_retries - 1:
                wait_time = (attempt + 1) * 3  # Exponential backoff
                logger.info(f"[{context}] Waiting {wait_time}s before retry...")
                await asyncio.sleep(wait_time)
                continue
            return {"sql_query": "ERROR", "message": "API rate limit exceeded"}
            
        except openai.error.APIError as e:
            logger.error(f"[{context}] OpenAI API error: {e}")
            if attempt < max_retries - 1:
                await asyncio.sleep(2)
                continue
            return {"sql_query": "ERROR", "message": f"OpenAI API error: {str(e)}"}
                
        except Exception as e:
            logger.error(f"[{context}] Unexpected error: {type(e).__name__}: {e}", exc_info=True)
            if attempt < max_retries - 1:
                await asyncio.sleep(2)
                continue
            return {
                "sql_query": "ERROR",
                "message": f"LLM call failed: {str(e)}"
            }
    
    return {"sql_query": "ERROR", "message": f"Max retries ({max_retries}) reached"}


async def select_tables_llm(user_query: str, 
    table_list: List[Dict],
    num_databases: int = 1,
    configured_databases: str = ""
) -> List[Dict]:
    """Use LLM to select relevant tables."""
    logger.info("[TABLE SELECTOR] Start")
    logger.debug(f"[TABLE SELECTOR] Query: {user_query}")
    logger.debug(f"[TABLE SELECTOR] Available tables: {len(table_list)}")
    
    table_list_text = "\n".join([
        f"- {t['full_name']}: {t.get('comment', 'No description')}"
        for t in table_list
    ])
    
    prompt = TABLE_SELECTOR_PROMPT.format(
        table_list=table_list_text,
        user_query=user_query,
        num_databases=num_databases,
        configured_databases=configured_databases
    )

    logger.debug(f"[TABLE SELECTOR] Prompt length: {len(prompt)}")
    
    try:
        system_message = """You are a table selector.

CRITICAL: You MUST respond with ONLY valid JSON. No markdown, no explanations, no text before or after.
Your response must start with { and end with }."""
        
        result = await call_llm_with_retry(
            prompt=prompt,
            system_message=system_message,
            context="TABLE SELECTOR"
        )
        
        if result.get("sql_query") == "ERROR":
            logger.error(f"[TABLE SELECTOR] LLM retry failed: {result.get('message')}")
            return table_list[:10]  # Fallback
        
        selected_names = result.get("selected_tables", [])
        
        # Map to full table objects
        selected = []
        for t in table_list:
            # Check exact full_name match first
            if t['full_name'] in selected_names:
                selected.append(t)
                continue
            
            # Also check if the LLM returned just the table name (without database/schema)
            table_basename = t['name'].lower()
            for sel_name in selected_names:
                sel_basename = sel_name.split('.')[-1].lower()
                if sel_basename == table_basename:
                    # Make sure this exact table object isn't already added
                    if t not in selected:
                        selected.append(t)
                    break
        
        # Log which databases were selected
        selected_dbs = set(t['database'] for t in selected)
        logger.info(f"[TABLE SELECTOR] Selected {len(selected)} tables from {len(selected_dbs)} database(s): {selected_dbs}")
        logger.info(f"[TABLE SELECTOR] Tables: {[t['name'] for t in selected]}")
        
        return selected if selected else table_list[:10]
        
    except Exception as e:
        logger.error("[TABLE SELECTOR] Unexpected error", exc_info=True)
        return table_list[:10]


async def generate_sql_llm_single(
    user_query: str,
    db_type: str,
    db_name: str,
    db_schema: str,
    full_schema: List[Dict],
    selected_tables: List[Dict]
) -> Dict:
    """Generate SQL for single database, single schema."""
    
    logger.info("[SQL GEN] Single-schema start")
    logger.debug(f"[SQL GEN] Input params: db_type={db_type}, db_name={db_name}, db_schema={db_schema}")
    logger.debug(f"[SQL GEN] User query: {user_query}")
    
    # ✅ FILTER SCHEMA TO ONLY SELECTED TABLES
    allowed_table_names = {normalize_table_name(t["name"]) for t in selected_tables}
    
    filtered_schema = [
        table_def for table_def in full_schema
        if normalize_table_name(table_def["table_name"]) in allowed_table_names
    ]
    
    logger.debug(f"[SQL GEN] Allowed tables: {sorted(allowed_table_names)}")
    logger.debug(f"[SQL GEN] Full schema tables: {len(full_schema)}")
    logger.debug(f"[SQL GEN] Filtered schema tables: {len(filtered_schema)}")
    
    if not filtered_schema:
        logger.error(f"[SQL GEN] ❌ FILTERED SCHEMA IS EMPTY!")
        return {
            "sql_query": "ERROR",
            "message": "Schema filtering removed all tables - check table name matching"
        }
    
    schema_json = json.dumps(filtered_schema, indent=2)
    
    prompt = SQL_GENERATOR_PROMPT.format(
        db_type=db_type,
        db_name=db_name,
        db_schema=db_schema,
        schema_json=schema_json,
        allowed_tables=", ".join(sorted(allowed_table_names)),
        user_query=user_query
    )
    
    logger.debug(f"[SQL GEN] Prompt length: {len(prompt)} chars")
    
    try:
        system_message = """You are an expert SQL generator.

CRITICAL: You MUST respond with ONLY valid JSON. No markdown, no explanations, no text before or after.
Your response must start with { and end with }."""
        
        result = await call_llm_with_retry(
            prompt=prompt,
            system_message=system_message,
            context="SQL GEN"
        )
        
        if not isinstance(result, dict):
            logger.error(f"[SQL GEN] ❌ Invalid result type: {type(result)}")
            return {
                "sql_query": "ERROR",
                "message": "Invalid response format from LLM"
            }
        
        # ✅ VALIDATE: Check if LLM used only allowed tables
        sql_query = result.get("sql_query", "")
        
        if sql_query == "ERROR":
            logger.warning(f"[SQL GEN] LLM returned ERROR: {result.get('message', 'No message')}")
            return result
        
        # Extract table names from SQL (FROM/JOIN clauses)
        used_tables = set(re.findall(r'(?:FROM|JOIN)\s+([a-zA-Z0-9_\.]+)', sql_query, re.IGNORECASE))
        logger.debug(f"[SQL GEN] Tables found in SQL: {used_tables}")

        normalized_used_tables = {normalize_table_name(t) for t in used_tables}
        logger.debug(f"[SQL GEN] Normalized tables: {normalized_used_tables}")
        
        # Check for hallucinated tables
        invalid_tables = normalized_used_tables - allowed_table_names
        
        if invalid_tables:
            logger.error(f"[SQL GEN] ❌ LLM used unauthorized tables: {invalid_tables}")
            return {
                "sql_query": "ERROR",
                "message": f"Generated SQL uses tables not in allowed list: {list(invalid_tables)}. Allowed: {list(allowed_table_names)}",
                "hallucinated_tables": list(invalid_tables),
                "allowed_tables": list(allowed_table_names)
            }
        
        logger.info(f"[SQL GEN] ✅ SQL validation passed")
        return result
        
    except Exception as e:
        logger.error(f"[SQL GEN] ❌ Unexpected error: {type(e).__name__}: {e}", exc_info=True)
        return {
            "sql_query": "ERROR",
            "message": f"SQL generation failed: {str(e)}"
        }


async def generate_sql_llm_multi_schema(
    user_query: str,
    db_type: str,
    db_name: str,
    schemas: List[Dict],
    selected_tables: List[Dict]
) -> Dict:
    """Generate SQL for single database with multiple schemas."""
    
    logger.info("[MULTI-SCHEMA] Start")
    
    # Extract unique schema names
    schema_names = list(set(s['schema'] for s in schemas))
    
    logger.debug(f"[MULTI-SCHEMA] DB: {db_name}, Type: {db_type}")
    logger.debug(f"[MULTI-SCHEMA] Schemas: {schema_names}")
    logger.debug(f"[MULTI-SCHEMA] Query: {user_query}")
    
    # ✅ FILTER SCHEMA TO ONLY SELECTED TABLES
    allowed_table_names = {normalize_table_name(t["name"]) for t in selected_tables}
    
    filtered_schema = [
        table_def for table_def in schemas
        if normalize_table_name(table_def["table_name"]) in allowed_table_names
    ]
    
    logger.debug(f"[MULTI-SCHEMA] Allowed tables: {sorted(allowed_table_names)}")
    logger.debug(f"[MULTI-SCHEMA] Filtered schema tables: {len(filtered_schema)}")
    
    if not filtered_schema:
        logger.error(f"[MULTI-SCHEMA] ❌ FILTERED SCHEMA IS EMPTY!")
        return {
            "sql_query": "ERROR",
            "message": "Schema filtering removed all tables - check normalize_table_name"
        }
    
    schema_json = json.dumps(filtered_schema, indent=2)
    
    prompt = MULTI_SCHEMA_PROMPT.format(
        db_type=db_type,
        db_name=db_name,
        schema_list=', '.join(schema_names),
        schema_json=schema_json,
        user_query=user_query
    )
    
    logger.debug(f"[MULTI-SCHEMA] Prompt length: {len(prompt)} chars")
    
    try:
        system_message = """You are an expert SQL generator for multi-schema databases.

CRITICAL: You MUST respond with ONLY valid JSON. No markdown, no explanations, no text before or after.
Your response must start with { and end with }."""
        
        result = await call_llm_with_retry(
            prompt=prompt,
            system_message=system_message,
            context="MULTI-SCHEMA"
        )
        
        if not isinstance(result, dict):
            logger.error(f"[MULTI-SCHEMA] ❌ Invalid result type: {type(result)}")
            return {
                "sql_query": "ERROR",
                "message": "Invalid response format from LLM"
            }
        
        sql_query = result.get("sql_query", "")
        
        if sql_query != "ERROR":
            used_tables = set(re.findall(r'(?:FROM|JOIN)\s+(\w+\.\w+|\w+)', sql_query, re.IGNORECASE))
            normalized_used_tables = {normalize_table_name(t) for t in used_tables}
            invalid_tables = normalized_used_tables - allowed_table_names
            
            if invalid_tables:
                logger.error(f"[MULTI-SCHEMA] ❌ LLM hallucinated tables: {invalid_tables}")
                return {
                    "sql_query": "ERROR",
                    "message": f"Generated SQL uses tables not in allowed list: {list(invalid_tables)}",
                    "hallucinated_tables": list(invalid_tables),
                    "allowed_tables": list(allowed_table_names)
                }
        
        logger.info(f"[MULTI-SCHEMA] ✅ SQL generated successfully")
        return result
        
    except Exception as e:
        logger.error(f"[MULTI-SCHEMA] ❌ Exception: {type(e).__name__}: {e}", exc_info=True)
        return {
            "sql_query": "ERROR",
            "message": f"SQL generation failed: {str(e)}"
        }


async def generate_sql_llm_cross_db(
    user_query: str,
    schemas: List[Dict],
    db_configs: List[Dict],
    selected_tables: List[Dict]
) -> Dict:
    """Generate execution plan for cross-database query."""
    
    logger.info("[CROSS-DB] Start")
    logger.debug(f"[CROSS-DB] Query: {user_query}")
    logger.debug(f"[CROSS-DB] DB configs: {len(db_configs)}")
    
    # Filter schema to only selected tables
    allowed_table_names = {normalize_table_name(t["name"]) for t in selected_tables}
    
    filtered_schema = [
        table_def for table_def in schemas
        if normalize_table_name(table_def["table_name"]) in allowed_table_names
    ]
    
    logger.debug(f"[CROSS-DB] Allowed tables: {sorted(allowed_table_names)}")
    logger.debug(f"[CROSS-DB] Filtered schema tables: {len(filtered_schema)}")
    
    # Create DB context with type information
    db_context_lines = []
    for cfg in db_configs:
        db_type = cfg['db_type']
        db_name = cfg['db_name']
        schemas_list = ', '.join(cfg['schemas'])
        
        if db_type == 'mysql':
            db_context_lines.append(f"MYSQL | Database: {db_name} (schemas are same as database)")
        else:
            db_context_lines.append(f"POSTGRESQL | Database: {db_name} | Schemas: {schemas_list}")
    
    db_context = "\n".join(db_context_lines)
    
    prompt = CROSS_DB_PROMPT.format(
        db_context=db_context,
        schema_json=json.dumps(filtered_schema, indent=2),
        user_query=user_query
    )
    
    logger.debug(f"[CROSS-DB] Prompt length: {len(prompt)} chars")
    
    try:
        system_message = """You are a cross-database query planner specializing in MySQL and PostgreSQL.

CRITICAL: 1. MYSQL: Use ONLY table names (no database prefix), NO FULL OUTER JOIN, NO EXCEPT/INTERSECT
2. POSTGRESQL: Use schema.table format, FULL OUTER JOIN is allowed
3. You MUST respond with ONLY valid JSON. No markdown, no explanations, no text before or after.
4. Your response must start with { and end with }.

Pay close attention to database type (MySQL vs PostgreSQL) and generate appropriate SQL syntax for each."""
        
        result = await call_llm_with_retry(
            prompt=prompt,
            system_message=system_message,
            context="CROSS-DB"
        )
        
        if "execution_plan" in result:
            for step in result["execution_plan"]:
                if step.get("db_type") == "mysql":
                    query = step.get("query", "")
                    if "FULL OUTER JOIN" in query.upper():
                        logger.error("[CROSS-DB] ❌ LLM generated FULL OUTER JOIN for MySQL!")
                        return {
                            "sql_query": "ERROR",
                            "message": "Generated MySQL query contains FULL OUTER JOIN which is not supported. MySQL only supports LEFT JOIN, RIGHT JOIN, and INNER JOIN."
                        }
        logger.info("[CROSS-DB] ✅ Plan generated successfully")
        return result
        
    except Exception as e:
        logger.error(f"[CROSS-DB] Error: {e}", exc_info=True)
        return {
            "sql_query": "ERROR",
            "message": f"Cross-DB planning failed: {str(e)}"
        }