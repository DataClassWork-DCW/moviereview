# hbase_client.py
import os
import happybase
from dotenv import load_dotenv

load_dotenv()

HBASE_HOST = os.getenv("HBASE_HOST", "localhost")
HBASE_PORT = int(os.getenv("HBASE_PORT", "9090"))

class HBaseClient:
    def __init__(self, host=None, port=None):
        self.host = host or HBASE_HOST
        self.port = port or HBASE_PORT
        self.conn = happybase.Connection(host=self.host, port=self.port, autoconnect=True)
        self.conn.open()

    def ensure_tables(self):
        tables = {
            'movies': {'info': dict(), 'stats': dict()},
            'users': {'info': dict()},
            'ratings': {'info': dict()},
            'comments': {'info': dict()},
            'scenes': {'info': dict()},
            'rewards': {'info': dict()},
            'tags': {'info': dict()},
            'daily_recommendations': {'info': dict()},
        }
        existing = self.conn.tables()
        for name, families in tables.items():
            if name.encode() not in existing:
                print(f"Creating table {name}")
                self.conn.create_table(name, {k: {} for k in families.keys()})

    # Generic API helpers
    def put(self, table, row_key, data: dict):
        t = self.conn.table(table)
        # data keys should already be 'family:qualifier'
        t.put(row_key, data)

    def get(self, table, row_key, columns=None):
        t = self.conn.table(table)
        return t.row(row_key, columns=columns)

    def scan(self, table, prefix=None, limit=None):
        t = self.conn.table(table)
        return t.scan(row_prefix=prefix.encode() if prefix else None, limit=limit)

    def delete(self, table, row_key, columns=None):
        t = self.conn.table(table)
        t.delete(row_key, columns=columns)

    def close(self):
        try:
            self.conn.close()
        except:
            pass
