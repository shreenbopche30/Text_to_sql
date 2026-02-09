#database.py
import asyncio
import pymysql
import psycopg
from typing import List, Dict
from config import DB_CONFIGS
import logging
import re

logger = logging.getLogger(__name__)  

async def list_databases(db_type: str) -> List[str]:
    """List all databases for given database type."""
    
    def _list():
        if db_type == 'mysql':
            conn = pymysql.connect(**DB_CONFIGS['mysql'])
            try:
                cursor = conn.cursor()
                cursor.execute("SHOW DATABASES")
                dbs = [row[0] for row in cursor.fetchall()]
                # Filter out system databases
                return [db for db in dbs if db not in ('information_schema', 'mysql', 'performance_schema', 'sys')]
            finally:
                conn.close()
        else:  # postgresql
            config = DB_CONFIGS['postgresql'].copy()
            config['dbname'] = 'postgres'
            conninfo = f"host={config['host']} port={config['port']} dbname={config['dbname']} user={config['user']} password={config['password']}"
            
            with psycopg.connect(conninfo) as conn:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT datname FROM pg_database WHERE datistemplate = false")
                    dbs = [row[0] for row in cursor.fetchall()]
                    return [db for db in dbs if db not in ('postgres', 'template0', 'template1')]
    
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _list)

async def list_schemas(db_type: str, db_name: str) -> List[str]:
    """List all schemas in a database."""
    
    def _list():
        if db_type == 'mysql':
            # In MySQL, schemas = databases
            return [db_name]
        else:  # postgresql
            config = DB_CONFIGS['postgresql'].copy()
            config['dbname'] = db_name
            conninfo = f"host={config['host']} port={config['port']} dbname={config['dbname']} user={config['user']} password={config['password']}"
            
            with psycopg.connect(conninfo) as conn:
                with conn.cursor() as cursor:
                    cursor.execute("""
                        SELECT schema_name 
                        FROM information_schema.schemata 
                        WHERE schema_name NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
                        ORDER BY schema_name
                    """)
                    return [row[0] for row in cursor.fetchall()]
    
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _list)

async def get_table_list(db_type: str, db_name: str, db_schema: str) -> List[Dict]:
    """Get list of tables with descriptions."""
    
    if db_type == 'mysql':
        query = f"""
        SELECT 
            TABLE_NAME AS name,
            TABLE_COMMENT AS comment
        FROM INFORMATION_SCHEMA.TABLES
        WHERE TABLE_SCHEMA = '{db_schema}'
          AND TABLE_TYPE = 'BASE TABLE'
        ORDER BY TABLE_NAME
        """
    else:  # postgresql
        query = f"""
        SELECT
            tablename AS name,
            obj_description((schemaname||'.'||tablename)::regclass) AS comment
        FROM pg_tables 
        WHERE schemaname = '{db_schema}'
        ORDER BY tablename
        """
    
    results = await execute_query(db_type, db_name, db_schema, query)
    return results

async def get_schema_for_tables(db_type: str, db_name: str, db_schema: str, tables: List[str]) -> List[Dict]:
    """Get detailed schema for selected tables."""
    
    table_list = "', '".join(tables)
    
    if db_type == 'mysql':
        query = f"""
        SELECT 
            c.TABLE_NAME,
            c.COLUMN_NAME,
            c.DATA_TYPE,
            c.IS_NULLABLE,
            c.COLUMN_KEY,
            c.COLUMN_COMMENT,
            t.TABLE_COMMENT
        FROM INFORMATION_SCHEMA.COLUMNS c
        JOIN INFORMATION_SCHEMA.TABLES t
            ON c.TABLE_SCHEMA = t.TABLE_SCHEMA
            AND c.TABLE_NAME = t.TABLE_NAME
        WHERE c.TABLE_SCHEMA = '{db_name}'
          AND c.TABLE_NAME IN ('{table_list}')
        ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION
        """
    else:  # postgresql
        query = f"""
        SELECT
            c.table_name,
            c.column_name,
            c.data_type,
            c.is_nullable,
            CASE 
                WHEN EXISTS (
                    SELECT 1
                    FROM information_schema.table_constraints tc
                    JOIN information_schema.key_column_usage ku 
                        ON tc.constraint_name = ku.constraint_name
                    WHERE tc.table_schema = c.table_schema
                      AND tc.table_name = c.table_name
                      AND ku.column_name = c.column_name
                      AND tc.constraint_type = 'PRIMARY KEY'
                ) THEN 'PRI' 
                ELSE '' 
            END AS column_key,
            '' AS column_comment,
            COALESCE(
                obj_description((quote_ident(c.table_schema)||'.'||quote_ident(c.table_name))::regclass),
                ''
            ) AS table_comment
        FROM information_schema.columns c
        WHERE c.table_schema = '{db_schema}'
          AND c.table_name IN ('{table_list}')
        ORDER BY c.table_name, c.ordinal_position
        """
    
    results = await execute_query(db_type, db_name, db_schema, query)
    
    # Group by table
    schema_by_table = {}
    for row in results:
        table_name = row.get('TABLE_NAME') or row.get('table_name')
        
        if table_name not in schema_by_table:
            schema_by_table[table_name] = {
                'table_name': table_name,
                'table_comment': row.get('TABLE_COMMENT') or row.get('table_comment', ''),
                'columns': []
            }
        
        schema_by_table[table_name]['columns'].append({
            'name': row.get('COLUMN_NAME') or row.get('column_name'),
            'type': row.get('DATA_TYPE') or row.get('data_type'),
            'nullable': (row.get('IS_NULLABLE') or row.get('is_nullable')) == 'YES',
            'key': row.get('COLUMN_KEY') or row.get('column_key', ''),
            'comment': row.get('COLUMN_COMMENT') or row.get('column_comment', '')
        })
    
    return list(schema_by_table.values())

async def execute_query(db_type: str, db_name: str, db_schema: str, query: str) -> List[Dict]:
    """Execute query and return results."""
    
    # VALIDATION: Check for common cross-database mistakes
    if db_type == 'mysql':
        # MySQL should NOT have schema.table references (except database.table which we'll allow)
        # Check for double qualification
        if re.search(rf'{db_name}\.{db_name}\.', query):
            raise ValueError(
                f"Invalid MySQL query: double database qualification '{db_name}.{db_name}.table' detected. "
                f"Use just 'table' or 'database.table'."
            )
        
        # Log warning if database.table is used (should just be 'table' since connection sets DB)
        db_qualified_tables = re.findall(rf'{db_name}\.(\w+)', query)
        if db_qualified_tables:
            logger.warning(
                f"[MYSQL] Query uses database-qualified tables: {db_qualified_tables}. "
                f"This works but is redundant since connection sets database context."
            )
    
    def _execute():
        if db_type == 'mysql':
            conn = pymysql.connect(
                **DB_CONFIGS['mysql'],
                database=db_name,  # Sets default database context
                cursorclass=pymysql.cursors.DictCursor
            )
            try:
                cursor = conn.cursor()
                logger.info(f"[MYSQL] Executing on database '{db_name}': {query[:100]}...")
                cursor.execute(query)
                results = cursor.fetchall()
                logger.info(f"[MYSQL] Retrieved {len(results)} rows")
                cursor.close()
                return results
            finally:
                conn.close()
        
        else:  # postgresql
            config = DB_CONFIGS['postgresql'].copy()
            config['dbname'] = db_name
            conninfo = f"host={config['host']} port={config['port']} dbname={config['dbname']} user={config['user']} password={config['password']}"
            
            with psycopg.connect(conninfo) as conn:
                with conn.cursor() as cursor:
                    logger.info(f"[POSTGRES] Executing on database '{db_name}', schema '{db_schema}': {query[:100]}...")
                    cursor.execute(query)
                    columns = [desc[0] for desc in cursor.description]
                    results = [dict(zip(columns, row)) for row in cursor.fetchall()]
                    logger.info(f"[POSTGRES] Retrieved {len(results)} rows")
                    return results
    
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _execute)

async def execute_cross_database_query(execution_plan: List[Dict], db_configs: List[Dict]) -> Dict[str, List[Dict]]:
    """Execute queries across multiple databases in parallel."""
    
    db_config_map = {cfg.db_name: cfg for cfg in db_configs}
    
    tasks = []
    for plan_step in execution_plan:
        db_name = plan_step['database']
        query = plan_step['query']
        
        config = db_config_map[db_name]
        
        # CRITICAL: Handle schema based on database type
        if config.db_type == 'mysql':
            # MySQL: schema field is ignored, database context is set via connection
            # The query should reference tables as `table` or `database.table`
            task = execute_query(
                db_type='mysql',
                db_name=db_name,
                db_schema=db_name,  # Pass db_name, but it won't be used for qualification
                query=query
            )
        else:  # PostgreSQL
            # PostgreSQL: use the schema from execution plan
            schema = plan_step.get('schema', 'public')
            task = execute_query(
                db_type='postgresql',
                db_name=db_name,
                db_schema=schema,
                query=query
            )
        
        tasks.append((plan_step['output_alias'], task))
    
    results = {}
    for alias, task in tasks:
        data = await task
        results[alias] = data
    
    return results

async def mysql_table_exists(db_name: str, table_name: str) -> bool:
    import asyncio
    import pymysql
    from config import DB_CONFIGS

    def _check():
        conn = pymysql.connect(
            **DB_CONFIGS['mysql'],
            database=db_name
        )
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT 1
                    FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_SCHEMA = %s
                      AND TABLE_NAME = %s
                    """,
                    (db_name, table_name)
                )
                return cursor.fetchone() is not None
        finally:
            conn.close()

    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _check)






# FULL VERSION WITH PANDAS - Uncomment when pandas is installed

def merge_results(results: Dict[str, List[Dict]], merge_strategy: Dict) -> List[Dict]:
    '''Merge query results based on strategy.'''
    import pandas as pd
    
    if merge_strategy['type'] == 'none':
        return list(results.values())[0]
    
    if merge_strategy['type'] == 'join':
        left_df = pd.DataFrame(results[merge_strategy['left']])
        right_df = pd.DataFrame(results[merge_strategy['right']])
        
        join_type_map = {
            'INNER': 'inner',
            'LEFT': 'left',
            'RIGHT': 'right',
            'OUTER': 'outer'
        }
        
        merged_df = pd.merge(
            left_df,
            right_df,
            left_on=merge_strategy['left_key'],
            right_on=merge_strategy['right_key'],
            how=join_type_map.get(merge_strategy['join_type'], 'inner')
        )
        
        return merged_df.to_dict('records')
    
    elif merge_strategy['type'] == 'join_multiple':
        # Sequential joins for 3+ tables
        join_type_map = {
            'INNER': 'inner',
            'LEFT': 'left',
            'RIGHT': 'right',
            'OUTER': 'outer'
        }
        
        # Start with first table
        joins = merge_strategy['joins']  # List of join specs
        current_df = pd.DataFrame(results[joins[0]['left']])
        
        # Sequentially join remaining tables
        for join_spec in joins:
            right_df = pd.DataFrame(results[join_spec['right']])
            current_df = pd.merge(
                current_df,
                right_df,
                left_on=join_spec['left_key'],
                right_on=join_spec['right_key'],
                how=join_type_map.get(join_spec.get('join_type', 'INNER'), 'inner')
            )
        
        return current_df.to_dict('records')
    
    elif merge_strategy['type'] == 'union':
        all_results = []
        for alias in merge_strategy['tables']:
            all_results.extend(results[alias])
        return all_results
    
    else:
        raise ValueError(f"Unknown merge strategy: {merge_strategy['type']}")
