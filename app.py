import os, sqlite3, secrets
from datetime import datetime
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", secrets.token_hex(32))
DB = os.getenv("DATABASE_PATH", "twins.db")
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()

def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
          email TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS chats(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          title TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages(
          id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
          role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lessons(
          id INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT NOT NULL,
          title TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL
        );
        """)

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        if not session.get("is_admin"):
            flash("هذه الصفحة مخصصة للمشرف فقط.", "error")
            return redirect(url_for("home"))
        return fn(*args, **kwargs)
    return wrapper

@app.context_processor
def inject_globals():
    return {"current_user": session.get("name"), "is_admin": session.get("is_admin", False)}

@app.route("/")
def index():
    return redirect(url_for("home") if session.get("user_id") else url_for("login"))

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if len(name) < 2 or "@" not in email or len(password) < 8:
            flash("اكتب اسمًا صحيحًا وبريدًا صالحًا وكلمة مرور من 8 أحرف على الأقل.", "error")
            return render_template("register.html")
        try:
            with db() as c:
                c.execute("INSERT INTO users(name,email,password,created_at) VALUES(?,?,?,?)",
                          (name, email, generate_password_hash(password), datetime.utcnow().isoformat()))
            flash("تم إنشاء حسابك. سجل الدخول الآن.", "success")
            return redirect(url_for("login"))
        except sqlite3.IntegrityError:
            flash("هذا البريد مسجل بالفعل.", "error")
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        with db() as c:
            user = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if user and check_password_hash(user["password"], password):
            session.clear()
            session.update(user_id=user["id"], name=user["name"],
                           is_admin=bool(ADMIN_EMAIL and email == ADMIN_EMAIL))
            return redirect(url_for("home"))
        flash("البريد الإلكتروني أو كلمة المرور غير صحيحة.", "error")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/home")
@login_required
def home():
    with db() as c:
        chats = c.execute("SELECT * FROM chats WHERE user_id=? ORDER BY id DESC", (session["user_id"],)).fetchall()
    return render_template("home.html", chats=chats)

@app.route("/chat/new", methods=["POST"])
@login_required
def new_chat():
    title = "محادثة جديدة"
    with db() as c:
        cur = c.execute("INSERT INTO chats(user_id,title,created_at) VALUES(?,?,?)",
                        (session["user_id"], title, datetime.utcnow().isoformat()))
        chat_id = cur.lastrowid
    return redirect(url_for("chat", chat_id=chat_id))

@app.route("/chat/<int:chat_id>")
@login_required
def chat(chat_id):
    with db() as c:
        convo = c.execute("SELECT * FROM chats WHERE id=? AND user_id=?",
                          (chat_id, session["user_id"])).fetchone()
        if not convo:
            return redirect(url_for("home"))
        messages = c.execute("SELECT role,content FROM messages WHERE chat_id=? ORDER BY id",
                             (chat_id,)).fetchall()
        chats = c.execute("SELECT * FROM chats WHERE user_id=? ORDER BY id DESC",
                          (session["user_id"],)).fetchall()
    return render_template("chat.html", convo=convo, messages=messages, chats=chats)

@app.route("/api/chat/<int:chat_id>", methods=["POST"])
@login_required
def api_chat(chat_id):
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    subject = (data.get("subject") or "عام").strip()[:60]
    if not message:
        return jsonify(error="اكتب سؤالك أولاً."), 400
    if len(message) > 5000:
        return jsonify(error="السؤال طويل جدًا. اختصره من فضلك."), 400
    with db() as c:
        convo = c.execute("SELECT id FROM chats WHERE id=? AND user_id=?",
                          (chat_id, session["user_id"])).fetchone()
        if not convo:
            return jsonify(error="المحادثة غير موجودة."), 404
        c.execute("INSERT INTO messages(chat_id,role,content,created_at) VALUES(?,?,?,?)",
                  (chat_id, "user", message, datetime.utcnow().isoformat()))
        history = c.execute("SELECT role,content FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 12",
                            (chat_id,)).fetchall()
        lessons = c.execute("SELECT subject,title,content FROM lessons WHERE subject IN (?, 'كل المواد') ORDER BY id DESC LIMIT 12",
                            (subject,)).fetchall()
    curriculum = "\n\n".join([f"المادة: {x['subject']} | الدرس: {x['title']}\n{x['content']}" for x in lessons])
    system_prompt = f"""أنت TWINS، مساعد تعليمي باللغة العربية لطلاب تانية بكالوريا.
أجب بوضوح وبأسلوب مصري مهذب، واشرح خطوات الحل بدل إعطاء النتيجة فقط.
المادة المحددة: {subject}.
اعتمد على محتوى المنهج المضاف إن وُجد:
{curriculum or 'لم يضف المشرف محتوى دراسيًا لهذه المادة بعد.'}
لا تخترع معلومة أو تنسب شيئًا للمنهج دون سند. إذا لم تكن متأكدًا فقل ذلك بوضوح واطلب نص السؤال أو الصفحة.
في المسائل، اكتب القانون والتعويض والخطوات والوحدة. لا تدّعِ أنك ترى كتابًا أو صورة لم تُرسل."""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        answer = "الموقع جاهز، لكن لم يتم ربط مفتاح الذكاء الاصطناعي بعد. يضيف مالك الموقع OPENAI_API_KEY في ملف البيئة لتفعيل الإجابات."
    else:
        try:
            client = OpenAI(api_key=api_key)
            history = list(reversed(history))
            input_items = [{"role": "system", "content": system_prompt}]
            input_items.extend({"role": x["role"], "content": x["content"]} for x in history)
            response = client.responses.create(
                model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
                input=input_items
            )
            answer = response.output_text.strip() or "لم أتمكن من تكوين إجابة. حاول مرة أخرى."
        except Exception:
            app.logger.exception("AI request failed")
            answer = "حصلت مشكلة أثناء الاتصال بالذكاء الاصطناعي. تأكد من إعدادات API وحاول مرة أخرى."
    with db() as c:
        c.execute("INSERT INTO messages(chat_id,role,content,created_at) VALUES(?,?,?,?)",
                  (chat_id, "assistant", answer, datetime.utcnow().isoformat()))
        count = c.execute("SELECT COUNT(*) n FROM messages WHERE chat_id=?", (chat_id,)).fetchone()["n"]
        if count <= 2:
            title = message[:38] + ("..." if len(message) > 38 else "")
            c.execute("UPDATE chats SET title=? WHERE id=?", (title, chat_id))
    return jsonify(answer=answer)

@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
    if request.method == "POST":
        subject = request.form.get("subject", "").strip()
        title = request.form.get("title", "").strip()
        content = request.form.get("content", "").strip()
        if subject and title and content:
            with db() as c:
                c.execute("INSERT INTO lessons(subject,title,content,created_at) VALUES(?,?,?,?)",
                          (subject, title, content, datetime.utcnow().isoformat()))
            flash("تمت إضافة المحتوى الدراسي إلى قاعدة TWINS.", "success")
        else:
            flash("أكمل جميع البيانات.", "error")
    with db() as c:
        users = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        lessons = c.execute("SELECT * FROM lessons ORDER BY id DESC").fetchall()
    return render_template("admin.html", users=users, lessons=lessons)

@app.route("/admin/lesson/<int:lesson_id>/delete", methods=["POST"])
@admin_required
def delete_lesson(lesson_id):
    with db() as c:
        c.execute("DELETE FROM lessons WHERE id=?", (lesson_id,))
    flash("تم حذف المحتوى.", "success")
    return redirect(url_for("admin"))

init_db()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)), debug=False)
