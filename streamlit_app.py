DEBUG = True
import streamlit as st
import requests
import pandas as pd

from ui_logs import LOG_BUFFER



API_BASE = "http://localhost:8000/api"

# Page config
st.set_page_config(
    page_title="Text-to-SQL Query Interface",
    page_icon="🔍",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Custom CSS
st.markdown("""
<style>
    .stButton>button {
        width: 100%;
    }
    .info-box {
        padding: 0.75rem;
        border-radius: 0.5rem;
        background-color: #e7f3ff;
        border-left: 4px solid #2196F3;
        margin-bottom: 1rem;
    }
    .warning-box {
        padding: 0.75rem;
        border-radius: 0.5rem;
        background-color: #fff3cd;
        border-left: 4px solid #ffc107;
        margin-bottom: 1rem;
    }
</style>
""", unsafe_allow_html=True)

# Initialize session state
if "db_configs" not in st.session_state:
    st.session_state.db_configs = []

if "query_history" not in st.session_state:
    st.session_state.query_history = []

if "last_result" not in st.session_state:
    st.session_state.last_result = None

# Helper functions
def load_databases(db_type):
    """Fetch list of databases from backend."""
    try:
        r = requests.get(f"{API_BASE}/databases/{db_type}", timeout=10)
        r.raise_for_status()
        return [d["name"] for d in r.json()["databases"]]
    except Exception as e:
        st.error(f"Failed to load databases: {str(e)}")
        return []

def load_schemas(db_type, db_name):
    """Fetch list of schemas from backend."""
    try:
        r = requests.get(f"{API_BASE}/schemas/{db_type}/{db_name}", timeout=10)
        r.raise_for_status()
        return r.json()["schemas"]
    except Exception as e:
        st.error(f"Failed to load schemas: {str(e)}")
        return []

def execute_query(query, db_configs):
    """Send query to backend and return results."""
    try:
        payload = {
            "query": query,
            "db_configs": db_configs
        }
        print("Executing query with payload:", payload)
        
        r = requests.post(
            f"{API_BASE}/query",
            json=payload,
            timeout=120
        )
        print("Received response:", r.status_code, r.text)
        if r.status_code != 200:
            return {
                "status": "error",
                "message": f"Backend error {r.status_code}: {r.text}"
            }
        
        if not r.text.strip():
          return {
            "status": "error",
            "message": "Backend returned empty response"
          }

        try:
          return r.json()
        except Exception:
          return {
            "status": "error",
            "message": "Invalid JSON from backend",
            "raw_response": r.text
          }

    
    except requests.exceptions.Timeout:
        return {
            "status": "error",
            "message": "Query timeout (>120s). Try a simpler query or add filters."
        }
    except Exception as e:
        return {
            "status": "error",
            "message": f"Request failed: {str(e)}"
        }

def get_config_summary(cfg):
    """Generate a summary string for a database config."""
    if cfg["db_type"] == "postgresql":
        if cfg.get("schemas"):
            return f"PostgreSQL: {cfg['db_name']} ({len(cfg['schemas'])} schemas)"
        else:
            return f"PostgreSQL: {cfg['db_name']}"
    else:  # mysql
        return f"MySQL: {cfg['db_name']}"

# Header
st.title("🔍 Text-to-SQL Query Interface")
st.markdown("### 🪵 Backend Logs")

with st.expander("Show backend logs", expanded=False):
    if LOG_BUFFER:
        st.code("\n".join(LOG_BUFFER), language="text")
    else:
        st.info("No logs yet.")
st.markdown("Ask questions in plain English, get SQL and results instantly")

# Sidebar for database configuration
with st.sidebar:
    st.header("⚙️ Database Configuration")
    
    # Explanation box
    st.markdown("""
    <div class="info-box">
        <b>💡 How it works:</b><br>
        • <b>PostgreSQL</b>: Select one database, then choose multiple schemas within it<br>
        • <b>MySQL</b>: Each "database" is separate - add multiple configs for cross-database queries
    </div>
    """, unsafe_allow_html=True)
    
    # Add database button
    col1, col2 = st.columns(2)
    with col1:
        if st.button("➕ PostgreSQL", use_container_width=True):
            st.session_state.db_configs.append({
                "db_type": "postgresql",
                "db_name": "",
                "schemas": []
            })
            st.rerun()
    
    with col2:
        if st.button("➕ MySQL", use_container_width=True):
            st.session_state.db_configs.append({
                "db_type": "mysql",
                "db_name": "",
                "schemas": []
            })
            st.rerun()
    
    st.divider()
    
    # Database configurations
    if not st.session_state.db_configs:
        st.info("👆 Click a button above to add a database")
    
    for idx, cfg in enumerate(st.session_state.db_configs):
        
        # Different UI based on database type
        if cfg["db_type"] == "postgresql":
            with st.expander(f"🐘 PostgreSQL DB {idx + 1}", expanded=True):
                
                st.markdown("""
                <div class="info-box" style="font-size: 0.85rem;">
                    📚 PostgreSQL has <b>schemas</b> (namespaces) within a single database.<br>
                    You can query multiple schemas in one go.
                </div>
                """, unsafe_allow_html=True)
                
                # Database selection
                databases = load_databases("postgresql")
                
                if databases:
                    selected_db = st.selectbox(
                        "📦 Database",
                        [""] + databases,
                        key=f"pg_db_{idx}",
                        help="Select the PostgreSQL database"
                    )
                    cfg["db_name"] = selected_db if selected_db else ""
                else:
                    st.warning("⚠️ No PostgreSQL databases found")
                    cfg["db_name"] = ""
                
                # Schema selection (multiselect)
                if cfg["db_name"]:
                    schemas = load_schemas("postgresql", cfg["db_name"])
                    
                    if schemas:
                        cfg["schemas"] = st.multiselect(
                            "📂 Schemas (select one or more)",
                            schemas,
                            default=cfg.get("schemas", []),
                            key=f"pg_schemas_{idx}",
                            help="Select schemas to query within this database"
                        )
                        
                        if cfg["schemas"]:
                            st.success(f"✓ Will query: {', '.join(cfg['schemas'])}")
                    else:
                        st.warning("No schemas found")
                        cfg["schemas"] = []
                else:
                    cfg["schemas"] = []
                
                # Remove button
                if st.button(f"🗑️ Remove", key=f"remove_pg_{idx}", use_container_width=True, type="secondary"):
                    st.session_state.db_configs.pop(idx)
                    st.rerun()
        
        else:  # MySQL
            with st.expander(f"🐬 MySQL DB {idx + 1}", expanded=True):
                
                st.markdown("""
                <div class="warning-box" style="font-size: 0.85rem;">
                    ⚠️ In MySQL, <b>schema = database</b>.<br>
                    Each database is separate. For cross-database queries, add multiple MySQL configs.
                </div>
                """, unsafe_allow_html=True)
                
                # Database selection
                databases = load_databases("mysql")
                
                if databases:
                    selected_db = st.selectbox(
                        "📦 Database (Schema)",
                        [""] + databases,
                        key=f"mysql_db_{idx}",
                        help="Select MySQL database to query"
                    )
                    cfg["db_name"] = selected_db if selected_db else ""
                    
                    # Auto-set schemas to match database name (MySQL convention)
                    if cfg["db_name"]:
                        cfg["schemas"] = [cfg["db_name"]]
                        st.info(f"ℹ️ Querying database: **{cfg['db_name']}**")
                else:
                    st.warning("⚠️ No MySQL databases found")
                    cfg["db_name"] = ""
                    cfg["schemas"] = []
                
                # Remove button
                if st.button(f"🗑️ Remove", key=f"remove_mysql_{idx}", use_container_width=True, type="secondary"):
                    st.session_state.db_configs.pop(idx)
                    st.rerun()
    
    # Summary of configurations
    if st.session_state.db_configs:
        st.divider()
        st.subheader("📋 Active Configurations")
        
        valid_configs = [
            c for c in st.session_state.db_configs
            if c.get("db_name") and c.get("schemas")
        ]
        
        if valid_configs:
            for cfg in valid_configs:
                if cfg["db_type"] == "postgresql":
                    st.text(f"🐘 {cfg['db_name']}")
                    for schema in cfg["schemas"]:
                        st.text(f"   └─ {schema}")
                else:
                    st.text(f"🐬 {cfg['db_name']}")
            
            # Cross-database warning
            if len(valid_configs) > 1:
                st.warning("⚡ Cross-database query mode: Results will be merged in Python")
        else:
            st.info("No valid configurations yet")
    
    st.divider()
    
    # Clear cache button
    if st.button("🔄 Clear Cache", use_container_width=True):
        try:
            requests.post(f"{API_BASE}/cache/clear", timeout=5)
            st.success("Cache cleared!")
        except Exception as e:
            st.error(f"Failed to clear cache: {str(e)}")
    
    # Query history
    if st.session_state.query_history:
        st.divider()
        st.subheader("📜 Recent Queries")
        for i, hist_query in enumerate(reversed(st.session_state.query_history[-5:])):
            if st.button(
                f"🔍 {hist_query[:35]}...",
                key=f"history_{i}",
                use_container_width=True
            ):
                st.session_state.current_query = hist_query
                st.rerun()

# Main content area
col1, col2 = st.columns([3, 1])

with col1:
    st.subheader("💬 Ask Your Question")

with col2:
    st.markdown("")
    st.markdown("")

# Query input
query = st.text_area(
    "Enter your query",
    value=st.session_state.get("current_query", ""),
    placeholder="e.g., Show me all orders from last month with customer names",
    height=120,
    key="query_input",
    help="Ask questions in plain English about your data"
)

# Quick example queries
st.markdown("**Quick examples:**")
example_cols = st.columns(4)

example_queries = [
    "show all vendors",
    "total sales by month",
    "find order 12345",
    "orders from last week"
]

for col, example in zip(example_cols, example_queries):
    with col:
        if st.button(f"📝 {example}", use_container_width=True):
            st.session_state.current_query = example
            st.rerun()

st.divider()

# Execute button
execute_col1, execute_col2, execute_col3 = st.columns([2, 1, 2])

with execute_col2:
    execute_button = st.button(
        "🚀 Execute Query",
        type="primary",
        use_container_width=True
    )

# Execute query
if execute_button:
    # Validation
    if not query.strip():
        st.error("⚠️ Please enter a query")
        st.stop()
    
    valid_configs = [
        c for c in st.session_state.db_configs
        if c.get("db_name") and c.get("schemas")
    ]
    
    if not valid_configs:
        st.error("⚠️ Please configure at least one database in the sidebar")
        st.stop()
    
    # Show what we're querying
    with st.expander("🔍 Query Configuration", expanded=False):
        st.write("**Databases being queried:**")
        for cfg in valid_configs:
            if cfg["db_type"] == "postgresql":
                st.write(f"- PostgreSQL: `{cfg['db_name']}` → Schemas: {', '.join([f'`{s}`' for s in cfg['schemas']])}")
            else:
                st.write(f"- MySQL: `{cfg['db_name']}`")
    
    # Add to history
    if query not in st.session_state.query_history:
        st.session_state.query_history.append(query)
    
    # Execute
    with st.spinner("🔄 Generating SQL and executing query..."):
        result = execute_query(query, valid_configs)
    
    # Store result
    st.session_state.last_result = result

# Display results
if st.session_state.last_result:
    result = st.session_state.last_result
    
    if result["status"] == "error":
        st.error(f"❌ {result['message']}")
    
    elif result["status"] == "success":
        data = result["data"]
        
        # Success message
        st.success(f"✅ {result['message']}")
        
        # Metrics row
        metric_cols = st.columns(4)
        
        with metric_cols[0]:
            st.metric("Rows Returned", data.get("row_count", 0))
        
        with metric_cols[1]:
            st.metric("Execution Time", f"{data.get('execution_time', 0):.2f}s")
        
        with metric_cols[2]:
            tables_used = data.get("tables_used", [])
            st.metric("Tables Used", len(tables_used) if tables_used else 0)
        
        with metric_cols[3]:
            is_cross_db = data.get("is_cross_database", False)
            query_type = "Cross-DB" if is_cross_db else "Single-DB"
            st.metric("Query Type", query_type)
        
        st.divider()
        
        # Tabs for different views
        tab1, tab2, tab3 = st.tabs(["📊 Data", "🧠 SQL Query", "ℹ️ Details"])
        
        with tab1:
            # Data table
            rows = data.get("rows", [])
            
            if rows:
                df = pd.DataFrame(rows)
                
                st.subheader(f"Query Results ({len(df)} rows)")
                
                # Display dataframe
                st.dataframe(
                    df,
                    use_container_width=True,
                    height=400
                )
                
                # Download button
                csv = df.to_csv(index=False)
                st.download_button(
                    label="📥 Download as CSV",
                    data=csv,
                    file_name="query_results.csv",
                    mime="text/csv"
                )
            else:
                st.info("No data returned from query")
        
        with tab2:
            # SQL query
            st.subheader("Generated SQL")
            
            if "sql_query" in data:
                sql_query = data["sql_query"]
                st.code(sql_query, language="sql")
                
                # Copy button
                if st.button("📋 Copy SQL"):
                    st.toast("SQL copied to clipboard!", icon="✅")
            
            # Execution plan for cross-database
            if data.get("execution_plan") and data.get("is_cross_database"):
                st.divider()
                st.subheader("🔀 Execution Plan (Cross-Database)")
                
                st.info("**Note:** Query executed across multiple databases, results merged in Python")
                
                for i, step in enumerate(data["execution_plan"], 1):
                    with st.expander(f"Step {i}: Query {step['database']}.{step['schema']}", expanded=True):
                        st.code(step["query"], language="sql")
                
                # Merge strategy
                if data.get("merge_strategy"):
                    merge = data["merge_strategy"]
                    if merge["type"] != "none":
                        st.markdown(f"**Merge Strategy:** `{merge['type'].upper()}`")
                        if merge["type"] == "join":
                            st.code(f"JOIN ON: {merge['left']}.{merge['left_key']} = {merge['right']}.{merge['right_key']}")
        
        with tab3:
            # Details
            st.subheader("Query Details")
            
            # Explanation
            if data.get("explanation"):
                st.markdown("**Explanation:**")
                st.info(data["explanation"])
            
            col1, col2 = st.columns(2)
            
            with col1:
                # Tables used
                if data.get("tables_used"):
                    st.markdown("**Tables Used:**")
                    for table in data["tables_used"]:
                        st.text(f"  • {table}")
            
            with col2:
                # Databases used
                if data.get("databases_used"):
                    st.markdown("**Databases Queried:**")
                    for db in data["databases_used"]:
                        st.text(f"  • {db}")
                
                # Schemas used
                if data.get("schemas_used"):
                    st.markdown("**Schemas Used:**")
                    for schema in data["schemas_used"]:
                        st.text(f"  • {schema}")
            
            # Query type explanation
            st.divider()
            if data.get("is_cross_database"):
                st.markdown("""
                <div class="warning-box">
                    <b>⚡ Cross-Database Query</b><br>
                    This query involved multiple databases. Data was fetched separately and merged using Python/Pandas.
                </div>
                """, unsafe_allow_html=True)
            else:
                st.markdown("""
                <div class="info-box">
                    <b>✓ Single-Database Query</b><br>
                    This query was executed natively by the database engine.
                </div>
                """, unsafe_allow_html=True)
            
            # Raw JSON (for debugging)
            with st.expander("🔍 Raw Response (Debug)"):
                st.json(data)

# Footer
st.divider()

footer_cols = st.columns([2, 1])
with footer_cols[0]:
    st.caption("Powered by GPT-4, FastAPI, and Streamlit | Multi-database Text-to-SQL Interface")

with footer_cols[1]:
    if st.button("ℹ️ About", use_container_width=True):
        st.info("""
        **PostgreSQL:** One database can have multiple schemas (namespaces). Queries within the same database are native.
        
        **MySQL:** Schema = Database. Cross-database queries require Python merging (unless on same server).
        """)