#model.py
from pydantic import BaseModel
from typing import List, Optional, Dict, Any

class SchemaConfig(BaseModel):
    db_type: str  # 'mysql' or 'postgresql'
    db_name: str
    schemas: List[str]

class QueryRequest(BaseModel):
    query: str
    db_configs: List[SchemaConfig]
    request_type: Optional[str] = "normal"
    last_sql: Optional[str] = None

class QueryResponse(BaseModel):
    status: str
    message: str
    data: Dict[str, Any]

class DatabaseListResponse(BaseModel):
    databases: List[Dict[str, Any]]

class SchemaListResponse(BaseModel):
    schemas: List[str]