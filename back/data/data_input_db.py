import os
import mysql.connector
from mysql.connector import errorcode


# —— 1. 配置数据库连接 —— #
db_config = {
    "host": "localhost",
    "user": "root",
    "password": "88888888",
    "database": "movie_review_db",
    "charset": "utf8mb4"
}

# —— 2. 建立连接 —— #
conn = mysql.connector.connect(**db_config)
cursor = conn.cursor()

# —— 3. 建表 —— #
create_table_sql = """
CREATE TABLE IF NOT EXISTS reviews_imdb (
    id INT PRIMARY KEY AUTO_INCREMENT,
    sentiment VARCHAR(20),   -- 正面 / 负面
    review_text TEXT,
    source_file VARCHAR(255),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) CHARSET=utf8mb4;
"""
cursor.execute(create_table_sql)
conn.commit()

# —— 4. 定义函数：把一个目录（pos / neg）里的所有文件读进来 —— #
def import_from_dir(dir_path, sentiment_label):
    """
    dir_path: 目录路径，例如 "aclImdb/train/pos"
    sentiment_label: "positive" 或 "negative"
    """
    count = 0
    for filename in os.listdir(dir_path):
        if not filename.lower().endswith(".txt"):
            continue
        file_path = os.path.join(dir_path, filename)
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                text = f.read()
        except UnicodeDecodeError:
            # 有时候文件编码不同，试试其他编码
            with open(file_path, "r", encoding="latin-1") as f:
                text = f.read()
        # 插入数据库
        sql = "INSERT INTO reviews_imdb (sentiment, review_text, source_file) VALUES (%s, %s, %s)"
        cursor.execute(sql, (sentiment_label, text, filename))
        count += 1
        if count % 500 == 0:
            conn.commit()  # 每 500 条提交一次，防止内存问题
    conn.commit()
    print(f"Imported {count} files from {dir_path}")

# —— 5. 指定你的影评数据集路径 —— #
base_dataset_path = r"D:\DataClassWork\Datause\aclImdb_v1\aclImdb"

# train 目录
train_pos = os.path.join(base_dataset_path, "train", "pos")
train_neg = os.path.join(base_dataset_path, "train", "neg")

# test 目录（如果导入测试集）
test_pos = os.path.join(base_dataset_path, "test", "pos")
test_neg = os.path.join(base_dataset_path, "test", "neg")

# —— 6. 调用导入 —— #
import_from_dir(train_pos, "positive")
import_from_dir(train_neg, "negative")
import_from_dir(test_pos, "positive")
import_from_dir(test_neg, "negative")

# —— 7. 关闭连接 —— #
cursor.close()
conn.close()

print("All done!")