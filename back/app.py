# app.py
"""
Flask 后端（完整实现版）—— 影评网站后端
- 使用 HBase (happybase) 作为存储
- 使用 Whoosh 作为倒排索引（本地文件索引）
- JWT 认证
- API 路由与函数命名遵循用户要求

注意：
- 请在环境变量或 .env 中设置 HBASE_HOST, HBASE_PORT, JWT_SECRET, WHOOSH_INDEX_DIR
- 需要运行 HBase thrift 服务并确保 happybase 能连接到 HBase
"""

import os
import time
import uuid
import re
import json
from functools import wraps
from datetime import datetime, date

from flask import Flask, request, jsonify, g
from werkzeug.security import generate_password_hash, check_password_hash
import jwt
import happybase
from whoosh.index import open_dir, create_in, exists_in
from whoosh.fields import Schema, TEXT, ID
from whoosh.qparser import MultifieldParser
from dotenv import load_dotenv

load_dotenv()

# -----------------------------
# 配置
# -----------------------------
HBASE_HOST = os.getenv("HBASE_HOST", "localhost")
HBASE_PORT = int(os.getenv("HBASE_PORT", "9090"))
JWT_SECRET = os.getenv("JWT_SECRET", "replace-this-secret")
JWT_ALGO = "HS256"
WHOOSH_INDEX_DIR = os.getenv("WHOOSH_INDEX_DIR", "indexdir")
WHOOSH_FIELDS = ["title", "director", "tags", "actors"]

# 敏感词（示例），实际建议放文件或表
SENSITIVE_WORDS = ["badword1", "badword2"]

# -----------------------------
# HBase 客户端封装（简单）
# -----------------------------
class HBaseClient:
    def __init__(self, host=HBASE_HOST, port=HBASE_PORT):
        self.host = host
        self.port = port
        self.conn = happybase.Connection(host=self.host, port=self.port, autoconnect=True)
        # open called by happybase by default upon operations; ensure connection availability
        try:
            self.conn.open()
        except Exception:
            pass

    def ensure_tables(self):
        """创建必要的表（若不存在）"""
        tables = {
            'movies': ['info', 'stats'],
            'users': ['info'],
            'ratings': ['info'],
            'comments': ['info'],
            'scenes': ['info'],
            'rewards': ['info'],
            'tags': ['info'],
            'daily_recommendations': ['info'],
        }
        existing = [t.decode() for t in self.conn.tables()]
        for name, families in tables.items():
            if name not in existing:
                print(f"[HBase] creating table {name}")
                self.conn.create_table(name, {f: {} for f in families})

    def put(self, table_name, row_key, data: dict):
        t = self.conn.table(table_name)
        # happybase expects bytes or str; use str
        t.put(row_key, {k: str(v) for k, v in data.items()})

    def get(self, table_name, row_key, columns=None):
        t = self.conn.table(table_name)
        # returns dict of bytes -> bytes
        row = t.row(row_key, columns=columns)
        return row if row else None

    def scan(self, table_name, prefix=None, limit=None):
        t = self.conn.table(table_name)
        if prefix:
            return t.scan(row_prefix=prefix.encode(), limit=limit)
        return t.scan(limit=limit)

    def delete(self, table_name, row_key, columns=None):
        t = self.conn.table(table_name)
        t.delete(row_key, columns=columns)

    def close(self):
        try:
            self.conn.close()
        except:
            pass

# 单例 HBase 客户端
hbase = HBaseClient()
# 若第一次运行，创建表
try:
    hbase.ensure_tables()
except Exception as e:
    print("[HBase] ensure_tables error:", e)

# -----------------------------
# Whoosh 索引工具
# -----------------------------
def create_whoosh_index(index_dir=WHOOSH_INDEX_DIR):
    if not os.path.exists(index_dir):
        os.mkdir(index_dir)
    schema = Schema(
        movie_id=ID(stored=True, unique=True),
        title=TEXT(stored=True),
        director=TEXT(stored=True),
        tags=TEXT(stored=True),
        actors=TEXT(stored=True)
    )
    if not exists_in(index_dir):
        ix = create_in(index_dir, schema)
        return ix
    else:
        return open_dir(index_dir)

def rebuild_index_from_hbase(index_dir=WHOOSH_INDEX_DIR):
    """
    遍历 HBase movies 表并重建 Whoosh 索引（管理员接口会调用）
    """
    ix = create_whoosh_index(index_dir)
    writer = ix.writer()
    # 如果是已有索引，先清空（通过 writer.mergetype? 最简单是创建新 indexdir）
    # whoosh 没有直接 clear 所以我们重新创建 indexdir directory by removing and recreate
    # 为简单性：先提交 writer 空然后 close，再重-create
    writer.commit()
    # remove index dir and recreate
    # NOTE: 为保持简单，这里用 naive 清空：删除目录并重新create_in
    import shutil
    shutil.rmtree(index_dir)
    os.mkdir(index_dir)
    ix = create_in(index_dir, ix.schema)
    writer = ix.writer()
    # scan movies and add docs
    for rk, data in hbase.scan('movies'):
        movie_id = rk.decode()
        title = data.get(b'info:title', b'').decode() if data.get(b'info:title') else ""
        director = data.get(b'info:director', b'').decode() if data.get(b'info:director') else ""
        tags = data.get(b'info:tags', b'').decode() if data.get(b'info:tags') else ""
        actors = data.get(b'info:actors', b'').decode() if data.get(b'info:actors') else ""
        writer.add_document(movie_id=movie_id, title=title, director=director, tags=tags, actors=actors)
    writer.commit()
    return ix

# lazy load index
if not os.path.exists(WHOOSH_INDEX_DIR) or not exists_in(WHOOSH_INDEX_DIR):
    try:
        create_whoosh_index(WHOOSH_INDEX_DIR)
    except Exception as e:
        print("[Whoosh] create index error:", e)

# -----------------------------
# JWT / Auth Helpers
# -----------------------------
def create_jwt(payload, exp_seconds=3600*24):
    payload = payload.copy()
    payload['exp'] = int(time.time()) + exp_seconds
    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)
    # PyJWT v2+ returns str
    if isinstance(token, bytes):
        token = token.decode()
    return token

def decode_jwt(token):
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
    except Exception:
        return None

def auth_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.headers.get('Authorization', None)
        if not auth or not auth.startswith("Bearer "):
            return jsonify({"error": "Authorization required"}), 401
        token = auth.split(" ", 1)[1]
        payload = decode_jwt(token)
        if not payload:
            return jsonify({"error": "Invalid token"}), 401
        # load user from HBase
        user_row = hbase.get('users', f"user:{payload['user_id']}")
        if not user_row:
            return jsonify({"error": "User not found"}), 401
        g.current_user = {
            'user_id': payload['user_id'],
            'username': user_row.get(b'info:username', b'').decode() if user_row.get(b'info:username') else '',
            'is_admin': user_row.get(b'info:is_admin', b'0').decode() == '1'
        }
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        # rely on auth_required to set g.current_user
        auth_res = auth_required(lambda *a, **k: None)
        # call to verify token
        auth_check = auth_res()
        if isinstance(auth_check, tuple):
            # if auth_required returned an error response, propagate
            return auth_check
        # now check admin
        if not g.current_user.get('is_admin', False):
            return jsonify({"error": "Admin privilege required"}), 403
        return f(*args, **kwargs)
    return decorated

# helper to create user in hbase
def create_user(username, email, password, is_admin=False, user_id=None):
    user_id = user_id or str(uuid.uuid4())
    password_hash = generate_password_hash(password)
    row_key = f"user:{user_id}"
    hbase.put('users', row_key, {
        'info:username': username,
        'info:email': email,
        'info:password_hash': password_hash,
        'info:is_admin': '1' if is_admin else '0'
    })
    return user_id

def verify_user_credentials(identifier, password):
    # naive scan; production 应用建议使用索引表
    for rk, data in hbase.scan('users'):
        username = data.get(b'info:username', b'').decode() if data.get(b'info:username') else ''
        email = data.get(b'info:email', b'').decode() if data.get(b'info:email') else ''
        if identifier == username or identifier == email:
            phash = data.get(b'info:password_hash', b'').decode() if data.get(b'info:password_hash') else ''
            if check_password_hash(phash, password):
                return rk.decode().split(':',1)[1]
    return None

# -----------------------------
# utils
# -----------------------------
def filter_text_fn(text):
    out = text
    for w in SENSITIVE_WORDS:
        out = re.sub(re.escape(w), '*' * len(w), out, flags=re.IGNORECASE)
    return out

def paginate(items, page, per_page=20):
    page = int(page) if str(page).isdigit() else 1
    start = (page - 1) * per_page
    return items[start: start + per_page]

# -----------------------------
# Flask app & routes
# -----------------------------
app = Flask(__name__)

# ---- register_user() ----
@app.route('/register', methods=['POST'])
def register_user():
    data = request.json or {}
    username = data.get('username')
    email = data.get('email')
    password = data.get('password')
    if not username or not email or not password:
        return jsonify({"error": "username, email and password required"}), 400
    # simple uniqueness check
    for rk, row in hbase.scan('users'):
        if row.get(b'info:username', b'').decode() == username or row.get(b'info:email', b'').decode() == email:
            return jsonify({"error": "user exists"}), 400
    user_id = create_user(username, email, password, is_admin=False)
    token = create_jwt({'user_id': user_id})
    return jsonify({"user_id": user_id, "token": token}), 201

# ---- login_user() ----
@app.route('/login', methods=['POST'])
def login_user():
    data = request.json or {}
    identifier = data.get('identifier')  # username or email
    password = data.get('password')
    if not identifier or not password:
        return jsonify({"error": "identifier and password required"}), 400
    user_id = verify_user_credentials(identifier, password)
    if not user_id:
        return jsonify({"error": "invalid credentials"}), 401
    token = create_jwt({'user_id': user_id})
    return jsonify({"user_id": user_id, "token": token}), 200

# ---- get_movies() ----
@app.route('/movies', methods=['GET'])
def get_movies():
    page = request.args.get('page', 1)
    filters = request.args.get('filters', '')
    # 简单实现：扫描 movies 表并返回分页（生产：使用索引或分页键）
    movies = []
    for rk, data in hbase.scan('movies'):
        mid = rk.decode()
        title = data.get(b'info:title', b'').decode() if data.get(b'info:title') else ''
        year = data.get(b'info:year', b'').decode() if data.get(b'info:year') else ''
        genres = data.get(b'info:genres', b'').decode().split(',') if data.get(b'info:genres') else []
        avg = data.get(b'stats:average_rating', b'0').decode() if data.get(b'stats:average_rating') else '0'
        num = data.get(b'stats:num_votes', b'0').decode() if data.get(b'stats:num_votes') else '0'
        movies.append({
            'movie_id': mid,
            'title': title,
            'year': year,
            'genres': genres,
            'average_rating': float(avg) if avg else 0.0,
            'num_votes': int(num) if num else 0
        })
    # filter by genres if filters present: filters=Action,Drama
    if filters:
        wanted = [f.strip() for f in filters.split(',') if f.strip()]
        movies = [m for m in movies if any(g in m.get('genres', []) for g in wanted)]
    movies_sorted = sorted(movies, key=lambda x: (-x['average_rating'], -x['num_votes']))
    paged = paginate(movies_sorted, page, per_page=20)
    return jsonify({"movies": paged, "page": int(page)}), 200

# ---- search_movies() ---- (Whoosh)
@app.route('/movies/search', methods=['GET'])
def search_movies():
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify({"errorMessage": "搜索关键词不能为空"}), 400
    # open index
    try:
        ix = open_dir(WHOOSH_INDEX_DIR)
    except Exception:
        # index not exists -> try to build
        try:
            rebuild_index_from_hbase(WHOOSH_INDEX_DIR)
            ix = open_dir(WHOOSH_INDEX_DIR)
        except Exception as e:
            return jsonify({"error": "search index error", "detail": str(e)}), 500

    with ix.searcher() as searcher:
        parser = MultifieldParser(WHOOSH_FIELDS, schema=ix.schema)
        query = parser.parse(q)
        results = searcher.search(query, limit=50)
        out = []
        for hit in results:
            out.append({
                "movie_id": hit.get("movie_id"),
                "title": hit.get("title"),
                "director": hit.get("director"),
                "tags": hit.get("tags"),
                "actors": hit.get("actors")
            })
    return jsonify({"movies": out}), 200

# ---- get_movie_by_id(movie_id) ----
@app.route('/movies/<movie_id>', methods=['GET'])
def get_movie_by_id(movie_id):
    row = hbase.get('movies', movie_id)
    if not row:
        return jsonify({"error": "movie not found"}), 404
    movie = {
        'movie_id': movie_id,
        'title': row.get(b'info:title', b'').decode() if row.get(b'info:title') else '',
        'year': row.get(b'info:year', b'').decode() if row.get(b'info:year') else '',
        'genres': row.get(b'info:genres', b'').decode().split(',') if row.get(b'info:genres') else [],
        'synopsis': row.get(b'info:synopsis', b'').decode() if row.get(b'info:synopsis') else '',
        'director': row.get(b'info:director', b'').decode() if row.get(b'info:director') else '',
        'actors': row.get(b'info:actors', b'').decode() if row.get(b'info:actors') else '',
        'average_rating': float(row.get(b'stats:average_rating', b'0').decode() or 0),
        'num_votes': int(row.get(b'stats:num_votes', b'0').decode() or 0)
    }
    return jsonify(movie), 200

# ---- add_movie() (admin) ----
@app.route('/movies', methods=['POST'])
@admin_required
def add_movie():
    data = request.json or {}
    required = ['movie_id', 'title']
    if not all(k in data for k in required):
        return jsonify({"error": "movie_id and title required"}), 400
    movie_id = data['movie_id'] if data['movie_id'].startswith('movie:') else f"movie:{data['movie_id']}"
    payload = {
        'info:title': data.get('title', ''),
        'info:year': str(data.get('year', '')),
        'info:genres': ",".join(data.get('genres', [])) if data.get('genres') else '',
        'info:synopsis': data.get('synopsis', ''),
        'info:director': data.get('director', ''),
        'info:actors': data.get('actors', ''),
        'info:tags': ",".join(data.get('tags', [])) if data.get('tags') else '',
        'stats:average_rating': str(data.get('average_rating', '0')),
        'stats:num_votes': str(data.get('num_votes', '0'))
    }
    hbase.put('movies', movie_id, payload)
    return jsonify({"message": "movie added", "movie_id": movie_id}), 201

# ---- update_movie(movie_id) (admin) ----
@app.route('/movies/<movie_id>', methods=['PUT'])
@admin_required
def update_movie(movie_id):
    data = request.json or {}
    updates = {}
    for key in ['title', 'year', 'genres', 'synopsis', 'director', 'actors', 'tags', 'average_rating', 'num_votes']:
        if key in data:
            if key == 'genres' or key == 'tags':
                updates[f'info:{key}'] = ",".join(data[key]) if isinstance(data[key], list) else data[key]
            elif key in ['average_rating', 'num_votes']:
                fam = 'stats' if key in ['average_rating', 'num_votes'] else 'info'
                updates[f'{fam}:{key}'] = str(data[key])
            else:
                updates[f'info:{key}'] = str(data[key])
    if not updates:
        return jsonify({"message": "no updates provided"}), 400
    hbase.put('movies', movie_id, updates)
    return jsonify({"message": "movie updated", "movie_id": movie_id}), 200

# ---- delete_movie(movie_id) (admin) ----
@app.route('/movies/<movie_id>', methods=['DELETE'])
@admin_required
def delete_movie(movie_id):
    hbase.delete('movies', movie_id)
    return jsonify({"message": "deleted", "movie_id": movie_id}), 200

# ---- batch_import_movies() (admin) ----
@app.route('/batch/import_movies', methods=['POST'])
@admin_required
def batch_import_movies():
    """
    支持两种方式：
    1) JSON body: [{"movie_id":"movie:ttxxx","title":"...","year":...}, ...]
    2) 上传文件（CSV/TSV）暂不实现文件解析（建议使用 imdb_import.py 脚本）
    """
    payload = request.json
    if not payload or not isinstance(payload, list):
        return jsonify({"error": "expected list of movies as JSON"}), 400
    count = 0
    for m in payload:
        mid = m.get('movie_id')
        if not mid:
            continue
        rk = mid if mid.startswith('movie:') else f"movie:{mid}"
        hbase.put('movies', rk, {
            'info:title': m.get('title',''),
            'info:year': str(m.get('year','')),
            'info:genres': ",".join(m.get('genres', [])) if m.get('genres') else '',
            'info:synopsis': m.get('synopsis', ''),
            'info:director': m.get('director',''),
            'info:actors': m.get('actors',''),
            'info:tags': ",".join(m.get('tags', [])) if m.get('tags') else '',
            'stats:average_rating': str(m.get('average_rating','0')),
            'stats:num_votes': str(m.get('num_votes','0'))
        })
        count += 1
    return jsonify({"imported": count}), 200

# ---- add_rating() ----
@app.route('/ratings', methods=['POST'])
@auth_required
def add_rating():
    data = request.json or {}
    movie_id = data.get('movie_id')
    rating = data.get('rating')
    if not movie_id or rating is None:
        return jsonify({"error": "movie_id and rating required"}), 400
    # ensure movie exists
    movie_row = hbase.get('movies', movie_id)
    if not movie_row:
        return jsonify({"error": "movie not found"}), 404
    ts = int(time.time() * 1000)
    rk = f"rating:{movie_id}:{g.current_user['user_id']}:{ts}"
    hbase.put('ratings', rk, {
        'info:user_id': g.current_user['user_id'],
        'info:movie_id': movie_id,
        'info:rating': str(rating),
        'info:timestamp': str(ts)
    })
    # 更新电影统计（简单增量）
    try:
        old_avg = float(movie_row.get(b'stats:average_rating', b'0').decode() or 0)
        old_count = int(movie_row.get(b'stats:num_votes', b'0').decode() or 0)
    except Exception:
        old_avg, old_count = 0.0, 0
    new_count = old_count + 1
    new_avg = (old_avg * old_count + float(rating)) / new_count if new_count > 0 else float(rating)
    hbase.put('movies', movie_id, {
        'stats:average_rating': str(round(new_avg, 2)),
        'stats:num_votes': str(new_count)
    })
    return jsonify({"message": "rating added"}), 201

# ---- add_comment() ----
@app.route('/comments', methods=['POST'])
@auth_required
def add_comment():
    data = request.json or {}
    movie_id = data.get('movie_id')
    comment_text = data.get('comment')
    if not movie_id or not comment_text:
        return jsonify({"error":"movie_id and comment required"}), 400
    # filter sensitive
    comment_text = filter_text_fn(comment_text)
    ts = int(time.time() * 1000)
    rk = f"comment:{movie_id}:{ts}:{uuid.uuid4().hex[:8]}"
    hbase.put('comments', rk, {
        'info:user_id': g.current_user['user_id'],
        'info:movie_id': movie_id,
        'info:comment_text': comment_text,
        'info:timestamp': str(ts)
    })
    return jsonify({"message": "comment added", "comment_id": rk}), 201

# ---- get_ratings(movie_id) ----
@app.route('/movies/<movie_id>/ratings', methods=['GET'])
def get_ratings(movie_id):
    page = request.args.get('page', 1)
    ratings = []
    prefix = f"rating:{movie_id}:".encode()
    for rk, data in hbase.scan('ratings', prefix=prefix):
        ratings.append({
            'rating_id': rk.decode(),
            'user_id': data.get(b'info:user_id', b'').decode() if data.get(b'info:user_id') else '',
            'rating': float(data.get(b'info:rating', b'0').decode()) if data.get(b'info:rating') else 0,
            'timestamp': int(data.get(b'info:timestamp', b'0').decode()) if data.get(b'info:timestamp') else 0
        })
    ratings = sorted(ratings, key=lambda x: x['timestamp'], reverse=True)
    paged = paginate(ratings, page, per_page=20)
    return jsonify({"ratings": paged, "page": int(page)}), 200

# ---- calculate_avg_rating(movie_id) ----
@app.route('/movies/<movie_id>/average_rating', methods=['GET'])
def calculate_avg_rating(movie_id):
    row = hbase.get('movies', movie_id)
    if not row:
        return jsonify({"error":"movie not found"}), 404
    avg = float(row.get(b'stats:average_rating', b'0').decode() or 0)
    num = int(row.get(b'stats:num_votes', b'0').decode() or 0)
    return jsonify({"movie_id": movie_id, "average_rating": avg, "num_votes": num}), 200

# ---- get_user_rewards(user_id) ----
@app.route('/users/<user_id>/rewards', methods=['GET'])
@auth_required
def get_user_rewards(user_id):
    # 仅本人或管理员
    if g.current_user['user_id'] != user_id and not g.current_user.get('is_admin'):
        return jsonify({"error":"forbidden"}), 403
    row = hbase.get('rewards', f"reward:{user_id}")
    if not row:
        return jsonify({"user_id": user_id, "points": 0, "claimed": False}), 200
    points = int(row.get(b'info:points', b'0').decode() or 0)
    claimed = row.get(b'info:claimed', b'0').decode() == '1'
    return jsonify({"user_id": user_id, "points": points, "claimed": claimed}), 200

# ---- claim_reward(user_id) ----
@app.route('/users/<user_id>/rewards', methods=['POST'])
@auth_required
def claim_reward(user_id):
    if g.current_user['user_id'] != user_id and not g.current_user.get('is_admin'):
        return jsonify({"error":"forbidden"}), 403
    rk = f"reward:{user_id}"
    row = hbase.get('rewards', rk)
    points = int(row.get(b'info:points', b'0').decode() or 0) if row else 0
    if points <= 0:
        return jsonify({"error":"no points to claim"}), 400
    hbase.put('rewards', rk, {'info:claimed': '1', 'info:points': '0'})
    return jsonify({"message":"reward claimed", "claimed_points": points}), 200

# ---- filter_text() ----
@app.route('/utils/filter_text', methods=['POST'])
def filter_text_route():
    data = request.json or {}
    text = data.get('text', '')
    return jsonify({"original": text, "filtered": filter_text_fn(text)}), 200

# ---- get_recommended_movies() ----
@app.route('/movies/recommend', methods=['GET'])
def get_recommended_movies():
    tags = request.args.get('tags', '')
    tags_list = [t.strip() for t in tags.split(',') if t.strip()]
    movies = []
    # 简单实现：从 tags 表中读取 info:movies 保存的逗号分隔 movie ids
    for tag in tags_list:
        row = hbase.get('tags', f"tag:{tag}")
        if row and row.get(b'info:movies'):
            mids = row.get(b'info:movies').decode().split(',')
            for mid in mids:
                if not mid:
                    continue
                mrow = hbase.get('movies', mid)
                if mrow:
                    movies.append({
                        'movie_id': mid,
                        'title': mrow.get(b'info:title', b'').decode() if mrow.get(b'info:title') else ''
                    })
    # 去重
    seen = set()
    uniq = []
    for m in movies:
        if m['movie_id'] not in seen:
            uniq.append(m); seen.add(m['movie_id'])
    return jsonify({"recommended": uniq[:50]}), 200

# ---- get_daily_movie() ----
@app.route('/movies/daily', methods=['GET'])
def get_daily_movie():
    today = date.today().isoformat()
    row = hbase.get('daily_recommendations', today)
    if not row or not row.get(b'info:movie_id'):
        return jsonify({"message": "no daily recommendation"}), 404
    mid = row.get(b'info:movie_id').decode()
    mrow = hbase.get('movies', mid)
    if not mrow:
        return jsonify({"error":"movie not found"}), 404
    return jsonify({"movie_id": mid, "title": mrow.get(b'info:title', b'').decode()}), 200

# ---- get_movie_scenes(movie_id) ----
@app.route('/movies/<movie_id>/scenes', methods=['GET'])
def get_movie_scenes(movie_id):
    scenes = []
    prefix = f"scene:{movie_id}:".encode()
    for rk, data in hbase.scan('scenes', prefix=prefix):
        scenes.append({
            'scene_id': rk.decode(),
            'uploader_id': data.get(b'info:uploader_id', b'').decode() if data.get(b'info:uploader_id') else '',
            'scene_text': data.get(b'info:scene_text', b'').decode() if data.get(b'info:scene_text') else '',
            'video_url': data.get(b'info:video_url', b'').decode() if data.get(b'info:video_url') else '',
            'timestamp': int(data.get(b'info:timestamp', b'0').decode() or 0)
        })
    scenes = sorted(scenes, key=lambda x: x['timestamp'], reverse=True)
    return jsonify({"scenes": scenes}), 200

# ---- add_movie_scene(movie_id) ----
@app.route('/movies/<movie_id>/scenes', methods=['POST'])
@auth_required
def add_movie_scene(movie_id):
    data = request.json or {}
    scene_text = data.get('scene_text', '')
    video_url = data.get('video_url', '')
    ts = int(time.time() * 1000)
    rk = f"scene:{movie_id}:{ts}:{uuid.uuid4().hex[:8]}"
    hbase.put('scenes', rk, {
        'info:movie_id': movie_id,
        'info:uploader_id': g.current_user['user_id'],
        'info:scene_text': scene_text,
        'info:video_url': video_url,
        'info:timestamp': str(ts)
    })
    return jsonify({"message": "scene added", "scene_id": rk}), 201

# ---- admin endpoint: rebuild whoosh index ----
@app.route('/admin/rebuild_index', methods=['POST'])
@admin_required
def admin_rebuild_index():
    try:
        rebuild_index_from_hbase(WHOOSH_INDEX_DIR)
        return jsonify({"message": "index rebuilt"}), 200
    except Exception as e:
        return jsonify({"error": "rebuild failed", "detail": str(e)}), 500

# -----------------------------
# 启动
# -----------------------------
if __name__ == '__main__':
    # 开发模式下可以开启 debug
    app.run(host='0.0.0.0', port=5000, debug=True)
