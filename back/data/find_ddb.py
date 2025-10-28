import mysql.connector

db_config = {
    'host': 'localhost',
    'user': 'root',
    'password': '88888888',
    'database': 'movie_review_db'
}

conn = mysql.connector.connect(**db_config)
cursor = conn.cursor()

# 查看所有表
cursor.execute("SHOW TABLES;")
tables = cursor.fetchall()
print("数据库里包含的表：", tables)

# 假设你的评论表叫 reviews，查看记录数量
cursor.execute("SELECT COUNT(*) FROM reviews;")
count = cursor.fetchone()[0]
print(f"reviews 表中共有 {count} 条记录")

# 查看前 5 条数据
cursor.execute("SELECT * FROM reviews LIMIT 5;")
for row in cursor.fetchall():
    print(row)

cursor.close()
conn.close()
