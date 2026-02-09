from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.requests import Request
from fastapi.staticfiles import StaticFiles
import sys
import uvicorn
import time
import traceback
import logging 
import re


from models import *
from database import *
from llm import *
from cache import get_cached, set_cached, clear_cache

app = FastAPI(title="Text-to-SQL API")

from logging_config import setup_logging
setup_logging()
import logging
logger = logging.getLogger(__name__)



logger = logging.getLogger("uvicorn.error")
logger.setLevel(logging.DEBUG)


# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)



@app.get("/")
async def root():
    return {"message": "Text-to-SQL API is running"}

@app.get("/api/databases/{db_type}")
async def get_databases(db_type: str):
    """List all databases for given type."""
    try:
        databases = await list_databases(db_type)
        return DatabaseListResponse(databases=[
            {"name": db, "type": db_type} for db in databases
        ])
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/schemas/{db_type}/{db_name}")
async def get_schemas(db_type: str, db_name: str):
    """List all schemas in database."""
    try:
        schemas = await list_schemas(db_type, db_name)
        return SchemaListResponse(schemas=schemas)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/query", response_model=QueryResponse)
async def text_to_sql(request: QueryRequest):
    """Main text-to-SQL endpoint."""
    logger.warning("🔥 /api/query HIT")

    print(f"\n{'='*60}")
    print(f"[DEBUG] Received db_configs:")
    for i, cfg in enumerate(request.db_configs):
        print(f"  Config {i+1}: type={cfg.db_type}, db={cfg.db_name}, schemas={cfg.schemas}")
    print(f"{'='*60}\n")
    start_time = time.time()
    
    try:
        # Collect tables from all databases/schemas
        all_tables = []
        
        for db_config in request.db_configs:
            for schema in db_config.schemas:
                cache_key = f"tables_{db_config.db_type}_{db_config.db_name}_{schema}"
                table_list = await get_cached(cache_key)
                
                if not table_list:
                    table_list = await get_table_list(
                        db_type=db_config.db_type,
                        db_name=db_config.db_name,
                        db_schema=schema
                    )
                    await set_cached(cache_key, table_list)
                
                for table in table_list:
                    table['full_name'] = f"{db_config.db_name}.{schema}.{table['name']}"
                    table['schema'] = schema
                    table['database'] = db_config.db_name
                    table['db_type'] = db_config.db_type
                
                all_tables.extend(table_list)
                databases_in_all_tables = set(t['database'] for t in all_tables)
                print(f"\n[VALIDATION] all_tables contains {len(all_tables)} tables from databases: {databases_in_all_tables}")
                if len(databases_in_all_tables) != len(request.db_configs):
                  print(f"⚠️ WARNING: Expected {len(request.db_configs)} databases, found {len(databases_in_all_tables)}")

        configured_dbs = list(set(f"{cfg.db_type}:{cfg.db_name}" for cfg in request.db_configs))
        db_context = "\n".join([f"- {db}" for db in configured_dbs])

        # Select relevant tables
        selected_tables = await select_tables_llm(
            user_query=request.query,
            table_list=all_tables,
            num_databases=len(request.db_configs),
            configured_databases=db_context
        )

        print(f"\n{'='*80}")
        print(f"[TABLE SELECTION DEBUG]")
        print(f"Total tables available: {len(all_tables)}")
        print(f"Tables selected: {len(selected_tables)}")
        print(f"\nAll available tables by database:")
        from collections import defaultdict
        available_by_db = defaultdict(list)
        for t in all_tables:
          available_by_db[t['database']].append(t['name'])
        for db, tables in available_by_db.items():
          print(f"  {db}: {tables}")

        print(f"\nSelected tables by database:")
        selected_by_db = defaultdict(list)
        for t in selected_tables:
          selected_by_db[t['database']].append(t['name'])
        for db, tables in selected_by_db.items():
          print(f"  {db}: {tables}")
        print(f"{'='*80}\n")

        print(f"\n[DEBUG] Table selector returned tables from these databases:")
        for db in set(t['database'] for t in selected_tables):
         db_tables = [t['name'] for t in selected_tables if t['database'] == db]
         print(f"  - {db}: {db_tables}")
        
        if not selected_tables:
            return QueryResponse(
                status="error",
                message="Could not identify relevant tables",
                data={}
            )
        
        # Group by database
        # Group by database AND schema
        # Separate MySQL and PostgreSQL tables
        mysql_tables = [t for t in selected_tables if t['db_type'] == 'mysql']
        pg_tables = [t for t in selected_tables if t['db_type'] == 'postgresql']

        # MySQL: check if multiple databases
        mysql_dbs = set(t['database'] for t in mysql_tables)

        # PostgreSQL: check databases and schemas
        pg_dbs = set(t['database'] for t in pg_tables)
        pg_db_schema_pairs = set((t['database'], t['schema']) for t in pg_tables)

        # Cross-database: multiple MySQL DBs, multiple PG DBs, or mix of both
        is_cross_database = (
           len(mysql_dbs) > 1 or  # Multiple MySQL databases
           len(pg_dbs) > 1 or     # Multiple PostgreSQL databases
           (len(mysql_dbs) > 0 and len(pg_dbs) > 0)  # MySQL + PostgreSQL mix
       )

        # Multi-schema: single PostgreSQL database with multiple schemas (MySQL can't do this)
        is_multi_schema = (
            not is_cross_database and
            len(pg_dbs) == 1 and
            len(mysql_dbs) == 0 and
            len(pg_db_schema_pairs) > 1
     )   
        
        print(f"\n{'='*60}")
        print(f"[ROUTING] Query: {request.query}")
        print(f"[ROUTING] Selected tables full info:")
        for t in selected_tables:
           print(f"  - {t['name']}: db={t['database']}, schema={t['schema']}, type={t['db_type']}")
        print(f"[ROUTING] MySQL tables: {len(mysql_tables)}")
        print(f"[ROUTING] MySQL databases: {mysql_dbs}")
        print(f"[ROUTING] PostgreSQL tables: {len(pg_tables)}")
        print(f"[ROUTING] PostgreSQL databases: {pg_dbs}")
        print(f"[ROUTING] PostgreSQL DB+Schema pairs: {pg_db_schema_pairs}")
        print(f"[ROUTING] is_cross_database: {is_cross_database}")
        print(f"[ROUTING] is_multi_schema: {is_multi_schema}")
        print(f"{'='*60}\n")
             
        logger.info(f"Selected tables: {[t['full_name'] for t in selected_tables]}")
        # Fetch schemas
        schemas_by_db = {}
        for table in selected_tables:
            key = (table['db_type'], table['database'], table['schema'])
            if key not in schemas_by_db:
                schemas_by_db[key] = []
            schemas_by_db[key].append(table['name'])
        
        all_schemas = []
        for (db_type, db_name, schema), tables in schemas_by_db.items():
            schema_details = await get_schema_for_tables(
                db_type=db_type,
                db_name=db_name,
                db_schema=schema,
                tables=tables
            )
            
            for table_detail in schema_details:
                table_detail['database'] = db_name
                table_detail['schema'] = schema
                table_detail['full_name'] = f"{db_name}.{schema}.{table_detail['table_name']}"
            
            all_schemas.extend(schema_details)
        
        # Generate SQL
        if is_cross_database:
            # Cross-database query
            plan_result = await generate_sql_llm_cross_db(
                user_query=request.query,
                schemas=all_schemas,
                db_configs=[cfg.dict() for cfg in request.db_configs],  # Convert Pydantic to dict
                selected_tables=selected_tables 
            )

            logger.info("plan result from genrate sql llm cross db")
            logger.debug("user_query=%s", request.query)
            logger.debug("schemas=%s", all_schemas)
            logger.debug("db_configs=%s", request.db_configs)

            
            if plan_result.get("sql_query") == "ERROR":
                return QueryResponse(
                    status="error",
                    message=plan_result.get("message", "Query planning failed"),
                    data=plan_result
                )
            
            # Execute cross-database
            query_results = await execute_cross_database_query(
                execution_plan=plan_result['execution_plan'],
                db_configs=request.db_configs
            )
            
            final_results = merge_results(
                results=query_results,
                merge_strategy=plan_result['merge_strategy']
            )
            
            if plan_result.get('final_columns') and plan_result['final_columns'] != ['*']:
                final_results = [
                    {k: row.get(k) for k in plan_result['final_columns']}
                    for row in final_results
                ]
            
            elapsed = time.time() - start_time
            
            return QueryResponse(
                status="success",
                message=f"Cross-database query executed in {elapsed:.2f}s. Found {len(final_results)} rows.",
                data={
                    "execution_plan": plan_result['execution_plan'],
                    "merge_strategy": plan_result['merge_strategy'],
                    "explanation": plan_result.get("explanation"),
                    "databases_used": list(set([step['database'] for step in plan_result['execution_plan']])),
                    "rows": final_results,
                    "row_count": len(final_results),
                    "execution_time": elapsed,
                    "is_cross_database": True
                }
            )
        
        elif is_multi_schema:
            # Single database, multiple schemas
            primary_db = selected_tables[0]
            schemas_involved = set(t['schema'] for t in selected_tables)
            
            print(f"\n{'='*60}")
            print(f"[MAIN] Detected MULTI-SCHEMA query")
            print(f"[MAIN] Database: {primary_db['database']}")
            print(f"[MAIN] Schemas involved: {schemas_involved}")
            print(f"[MAIN] Tables selected: {[t['name'] for t in selected_tables]}")
            print(f"{'='*60}\n")
            
            sql_result = await generate_sql_llm_multi_schema(
                user_query=request.query,
                db_type=primary_db['db_type'],
                db_name=primary_db['database'],
                schemas=all_schemas,
                selected_tables=selected_tables
            )

            logger.debug("=== GENERATED SQL (MULTI-SCHEMA) ===")
            logger.debug(sql_result.get("sql_query"))
            logger.debug("=== END GENERATED SQL ===")


            if not isinstance(sql_result, dict):
                logger.error(f"[API] LLM returned invalid type: {type(sql_result)}")
                return QueryResponse(
                    status="error",
                    message="Internal error: invalid LLM response format",
                    data={}
                )
 
            logger.info(f"[SQL RESULT] {sql_result}")
            logger.debug("user_query=%s", request.query)
            logger.debug("db_type=%s", primary_db['db_type'])
            logger.debug("db_name=%s", primary_db['database'])
            logger.debug("schemas=%s", all_schemas)
            
            if sql_result.get("sql_query") == "ERROR":
                # Return detailed error with debug info
                error_response = QueryResponse(
                    status="error",
                    message=sql_result.get("message", "Multi-schema SQL generation failed"),
                    data={
                        "error_details": sql_result,
                        "debug_info": sql_result.get("debug_info", {}),
                        "is_multi_schema": True,
                        "database": primary_db['database'],
                        "schemas": list(set(t['schema'] for t in selected_tables)),
                        "tables_selected": [t['name'] for t in selected_tables]
                    }
                )
                print(f"\n[MAIN] ❌ Returning error response")
                print(f"[MAIN] Error: {sql_result.get('message')}")
                return error_response
            
            # Execute on first schema (doesn't matter which, it's same DB)
            results = await execute_query(
                db_type=primary_db['db_type'],
                db_name=primary_db['database'],
                db_schema=primary_db['schema'],
                query=sql_result["sql_query"]
            )
            
            elapsed = time.time() - start_time
            
            print(f"\n[MAIN] ✅ Multi-schema query succeeded")
            print(f"[MAIN] Returned {len(results)} rows in {elapsed:.2f}s\n")
            
            return QueryResponse(
                status="success",
                message=f"Multi-schema query executed in {elapsed:.2f}s. Found {len(results)} rows.",
                data={
                    "sql_query": sql_result["sql_query"],
                    "explanation": sql_result.get("explanation"),
                    "schemas_used": sql_result.get("schemas_used"),
                    "tables_used": sql_result.get("tables_used"),
                    "rows": results,
                    "row_count": len(results),
                    "execution_time": elapsed,
                    "is_cross_database": False,
                    "is_multi_schema": True
                }
            )
        
        else:
            # Single database, single schema
            primary_db = selected_tables[0]

            sql_result = await generate_sql_llm_single(
                user_query=request.query,
                db_type=primary_db['db_type'],
                db_name=primary_db['database'],
                db_schema=primary_db['schema'],
                full_schema=all_schemas,
                selected_tables=selected_tables
            )

            logger.info("sql result from generate sql llm single")
            logger.debug(f"sql_result={sql_result}")
            logger.debug(f"user_query={request.query}")
            logger.debug(f"db_type={primary_db['db_type']}")
            logger.debug(f"db_name={primary_db['database']}")

            # 🔴 FIRST: handle LLM failure
            if sql_result.get("sql_query") == "ERROR":
                return QueryResponse(
                    status="error",
                    message=sql_result.get("message", "SQL generation failed"),
                    data=sql_result
                )

            # 🔒 TABLE VALIDATION (MYSQL + POSTGRES)
            raw_tables = re.findall(
                r'(?:FROM|JOIN)\s+([\w\."`]+)',
                sql_result.get("sql_query", ""),
                re.IGNORECASE
            )

            if not raw_tables:
                return QueryResponse(
                    status="error",
                    message="No tables detected in generated SQL",
                    data={"sql_query": sql_result.get("sql_query")}
                )

            for raw in raw_tables:
                parts = raw.strip('`"').split(".")

                # ---------- MYSQL RULES ----------
                if primary_db['db_type'] == 'mysql':
                    # ❌ db.schema.table NOT allowed
                    if len(parts) == 3:
                        return QueryResponse(
                            status="error",
                            message="Invalid MySQL table reference (db.schema.table is not allowed)",
                            data={"invalid_reference": raw}
                        )

                    table = parts[-1].lower()

                    exists = await mysql_table_exists(
                        primary_db['database'],
                        table
                    )
                    if not exists:
                        return QueryResponse(
                            status="error",
                            message=f"Table '{table}' does not exist in database '{primary_db['database']}'",
                            data={"sql_query": sql_result.get("sql_query")}
                        )

                # ---------- POSTGRES RULES ----------
                elif primary_db['db_type'] == 'postgresql':
                    # ❌ database.schema.table NOT allowed
                    if len(parts) == 3:
                        return QueryResponse(
                            status="error",
                            message="Invalid PostgreSQL table reference (database.schema.table is not allowed)",
                            data={"invalid_reference": raw}
                        )
                    # schema.table or table is OK → no existence check here (already schema-driven)

            # ✅ EXECUTE ONLY AFTER VALIDATION
            results = await execute_query(
                db_type=primary_db['db_type'],
                db_name=primary_db['database'],
                db_schema=primary_db['schema'],
                query=sql_result["sql_query"]
            )

            elapsed = time.time() - start_time

            return QueryResponse(
                status="success",
                message=f"Query executed in {elapsed:.2f}s. Found {len(results)} rows.",
                data={
                    "sql_query": sql_result["sql_query"],
                    "explanation": sql_result.get("explanation"),
                    "tables_used": sql_result.get("tables_used"),
                    "rows": results,
                    "row_count": len(results),
                    "execution_time": elapsed,
                    "is_cross_database": False
                }
            )
    
    except Exception as e:
        logger.exception("Unhandled exception in text_to_sql")
        raise

@app.post("/api/cache/clear")
async def clear_cache_endpoint():
    """Clear all cached data."""
    await clear_cache()
    return {"message": "Cache cleared successfully"}

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled exception")
    return JSONResponse(
        status_code=500,
        content={
            "status": "error",
            "message": str(exc),
            "traceback": traceback.format_exc()
        }
    )