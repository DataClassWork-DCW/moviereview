# build_index.py
from whoosh.fields import Schema, TEXT, ID
from whoosh.index import create_in
import os
import happybase

# 定义索引 schema
schema = Schema(
    movie_id=ID(stored=True, unique=True),
    title=TEXT(stored=True),
    director=TEXT(stored=True),
    tags=TEXT(stored=True),
    actors=TEXT(stored=True)
)

# 创建索引目录
if not os.path.exists("indexdir"):
    os.mkdir("indexdir")

ix = create_in("indexdir", schema)
writer = ix.writer()

# 连接 HBase
connection = happybase.Connection('localhost')  # 修改为你的 HBase 地址
table = connection.table('movies')

# 遍历 HBase 数据并写入索引
for key, data in table.scan():
    movie_id = key.decode("utf-8")
    title = data.get(b'info:title', b'').decode("utf-8")
    director = data.get(b'info:director', b'').decode("utf-8")
    tags = data.get(b'info:tags', b'').decode("utf-8")
    actors = data.get(b'info:actors', b'').decode("utf-8")

    writer.add_document(
        movie_id=movie_id,
        title=title,
        director=director,
        tags=tags,
        actors=actors
    )

writer.commit()
print("✅ Whoosh 索引构建完成！")
