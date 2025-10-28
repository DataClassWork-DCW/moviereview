# auth.py
import os
import time
import uuid
from functools import wraps
from flask import request, jsonify, g
import jwt
from werkzeug.security import generate_password_hash, check_password_hash
from hbase_client import HBaseClient

JWT_SECRET = os.getenv("JWT_SECRET", "replace-with-strong-secret")
JWT_ALGO = "HS256"

hbase = HBaseClient()

def create_jwt(payload, exp_seconds=3600*24):
    payload = payload.copy()
    payload['exp'] = int(time.time()) + exp_seconds
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)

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
        g.current_user = {'user_id': payload['user_id'], 'username': user_row.get(b'info:username', b'').decode()}
        g.current_user['is_admin'] = user_row.get(b'info:is_admin', b'0').decode() == '1'
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    @wraps(f)
    @auth_required
    def decorated(*args, **kwargs):
        if not getattr(g, 'current_user', {}).get('is_admin', False):
            return jsonify({"error": "Admin privilege required"}), 403
        return f(*args, **kwargs)
    return decorated

# helper for creating users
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

def verify_user_credentials(username_or_email, password):
    # naive scan search for username or email (for demo). In production, create index table.
    for row_key, data in hbase.scan('users'):
        if data.get(b'info:username', b'').decode() == username_or_email or data.get(b'info:email', b'').decode() == username_or_email:
            phash = data.get(b'info:password_hash', b'').decode()
            if check_password_hash(phash, password):
                user_id = row_key.decode().split(":",1)[1]
                return user_id
    return None

