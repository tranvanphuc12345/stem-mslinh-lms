import os
import secrets
import sqlite3
from datetime import datetime
from functools import wraps
from pathlib import Path

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash


BASE_DIR = Path(__file__).resolve().parent
DATABASE = Path(os.environ.get("LMS_DATABASE_PATH", str(BASE_DIR / "lms.db")))

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("LMS_SECRET_KEY") or secrets.token_hex(32),
    DATABASE=str(DATABASE),
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
)


def local_timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def get_db():
    if "db" not in g:
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'student' CHECK(role IN ('student','teacher','admin')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    slug TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL,
    thumbnail TEXT,
    category TEXT NOT NULL DEFAULT 'stem',
    teacher_id INTEGER NOT NULL REFERENCES users(id),
    published INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS enrollments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    student_name TEXT,
    preferred_time TEXT,
    learning_goal TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
    enrolled_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TEXT,
    reviewed_by INTEGER REFERENCES users(id),
    review_note TEXT,
    UNIQUE(user_id, course_id)
);
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    video_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    UNIQUE(course_id, position)
);
CREATE TABLE IF NOT EXISTS quizzes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id INTEGER NOT NULL UNIQUE REFERENCES lessons(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    pass_percent INTEGER NOT NULL DEFAULT 70
);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quiz_id INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    prompt TEXT NOT NULL,
    question_type TEXT NOT NULL DEFAULT 'multiple_choice',
    image_path TEXT,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS answer_options (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    is_correct INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS lesson_progress (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    lesson_id INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
    video_percent REAL NOT NULL DEFAULT 0,
    quiz_passed INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, lesson_id)
);
CREATE TABLE IF NOT EXISTS quiz_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    quiz_id INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    score REAL,
    passed INTEGER,
    status TEXT NOT NULL DEFAULT 'pending_review',
    feedback TEXT,
    graded_by INTEGER REFERENCES users(id),
    graded_at TEXT,
    submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS student_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id INTEGER NOT NULL REFERENCES quiz_attempts(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    option_id INTEGER REFERENCES answer_options(id),
    answer_text TEXT,
    UNIQUE(attempt_id,question_id)
);
CREATE TABLE IF NOT EXISTS activity_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    activity_type TEXT NOT NULL,
    lesson_id INTEGER REFERENCES lessons(id) ON DELETE SET NULL,
    occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_lessons_course ON lessons(course_id, position);
CREATE INDEX IF NOT EXISTS idx_enrollments_course ON enrollments(course_id);
CREATE INDEX IF NOT EXISTS idx_progress_user ON lesson_progress(user_id);
CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def init_db(seed=True):
    db = get_db()
    db.executescript(SCHEMA)
    migrate_db(db)
    if seed and not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        seed_db(db)
    ensure_catalog_courses(db)
    ensure_course_curricula(db)
    import_docx_exercises(db)
    db.commit()


def migrate_db(db):
    """Bổ sung cột cho database đã tạo từ phiên bản trước."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(enrollments)")}
    additions = {
        "student_name": "TEXT",
        "preferred_time": "TEXT",
        "learning_goal": "TEXT",
        "status": "TEXT NOT NULL DEFAULT 'approved'",
        "reviewed_at": "TEXT",
        "reviewed_by": "INTEGER REFERENCES users(id)",
        "review_note": "TEXT",
    }
    for name, definition in additions.items():
        if name not in columns:
            db.execute(f"ALTER TABLE enrollments ADD COLUMN {name} {definition}")
    question_columns = {row["name"] for row in db.execute("PRAGMA table_info(questions)")}
    for name, definition in {"question_type": "TEXT NOT NULL DEFAULT 'multiple_choice'", "image_path": "TEXT"}.items():
        if name not in question_columns:
            db.execute(f"ALTER TABLE questions ADD COLUMN {name} {definition}")
    attempt_columns = {row["name"] for row in db.execute("PRAGMA table_info(quiz_attempts)")}
    for name, definition in {
        "status": "TEXT NOT NULL DEFAULT 'graded'", "feedback": "TEXT",
        "graded_by": "INTEGER REFERENCES users(id)", "graded_at": "TEXT"
    }.items():
        if name not in attempt_columns:
            db.execute(f"ALTER TABLE quiz_attempts ADD COLUMN {name} {definition}")
    course_columns = {row["name"] for row in db.execute("PRAGMA table_info(courses)")}
    if "category" not in course_columns:
        db.execute("ALTER TABLE courses ADD COLUMN category TEXT NOT NULL DEFAULT 'stem'")


def seed_db(db):
    admin_email = os.environ.get("LMS_ADMIN_EMAIL", "admin@localhost").strip()
    admin_password = os.environ.get("LMS_ADMIN_PASSWORD") or secrets.token_urlsafe(24)
    db.execute("INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,?)",
               ("Quản trị viên", admin_email, generate_password_hash(admin_password), "admin"))
    admin_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    demo_student_password = os.environ.get("LMS_DEMO_STUDENT_PASSWORD") or secrets.token_urlsafe(24)
    db.execute("INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,?)",
               ("Học viên mẫu", "student@example.com", generate_password_hash(demo_student_password), "student"))
    db.execute("INSERT INTO courses(title,slug,description,thumbnail,teacher_id) VALUES(?,?,?,?,?)",
               ("Nhập môn STEM", "nhap-mon-stem", "Khóa học nền tảng giúp học viên làm quen với tư duy khoa học, công nghệ, kỹ thuật và toán học.",
                "/static/img/courses-1.jpg", admin_id))
    course_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    lessons = [
        ("Bài 1: Vòng bi hoạt động như thế nào?", "Khám phá nguyên lý cơ khí của vòng bi qua hoạt hình Design Squad.", "RihQOUNsN9c"),
        ("Bài 2: Thiết kế nhà vui chơi bằng bìa carton", "Vận dụng đo lường, hình học và quy trình thiết kế kỹ thuật.", "O8AMJkqo2lw"),
        ("Bài 3: Kỹ sư nhí – Thiết kế bàn ăn", "Quan sát cách một kỹ sư nhí xác định vấn đề và thử nghiệm giải pháp.", "Zx2mwh-Jps0"),
    ]
    for position, (title, description, video_id) in enumerate(lessons, 1):
        db.execute("INSERT INTO lessons(course_id,title,description,video_id,position) VALUES(?,?,?,?,?)",
                   (course_id, title, description, video_id, position))
        lesson_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute("INSERT INTO quizzes(lesson_id,title,pass_percent) VALUES(?,?,70)",
                   (lesson_id, f"Bài kiểm tra: {title}"))
        quiz_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        sample_questions = [
            ("Điều kiện xem video để hoàn thành bài học là bao nhiêu?", [
                ("50%", 0), ("75%", 1), ("100%", 0)]),
            ("Sau khi xem video, học viên cần làm gì để mở bài tiếp theo?", [
                ("Không cần làm gì", 0), ("Hoàn thành bài kiểm tra", 1), ("Đăng xuất", 0)]),
        ]
        for qpos, (prompt, options) in enumerate(sample_questions, 1):
            db.execute("INSERT INTO questions(quiz_id,prompt,position) VALUES(?,?,?)", (quiz_id, prompt, qpos))
            qid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.executemany("INSERT INTO answer_options(question_id,label,is_correct) VALUES(?,?,?)",
                           [(qid, label, correct) for label, correct in options])


def ensure_catalog_courses(db):
    db.execute("UPDATE users SET name='Linh Cao' WHERE email='admin@stemmslinh.edu.vn' AND name='Quản trị viên'")
    admin = db.execute("SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
    if not admin:
        return
    catalog = [
        ("Toán tư duy & ứng dụng", "toan-tu-duy", "Xây dựng tư duy logic, kỹ năng giải quyết vấn đề và ứng dụng toán học vào các dự án STEM thực tế.", "/static/img/course-math.svg"),
        ("Vật lý khám phá", "vat-ly-kham-pha", "Khám phá điện, quang học, lực và năng lượng qua video thí nghiệm cùng bài tập thực hành.", "/static/img/course-physics.svg"),
        ("Tiếng Anh học thuật", "tieng-anh-hoc-thuat", "Phát triển từ vựng, đọc hiểu và khả năng trình bày các ý tưởng khoa học bằng tiếng Anh.", "/static/img/course-english.svg"),
    ]
    for title, slug, description, thumbnail in catalog:
        db.execute("INSERT OR IGNORE INTO courses(title,slug,description,thumbnail,teacher_id) VALUES(?,?,?,?,?)",
                   (title, slug, description, thumbnail, admin["id"]))
    updates = [
        ("Nhập môn STEM", "Khóa học liên môn qua các dự án cơ khí, mạch điện, thiết kế và tư duy giải quyết vấn đề.", "/static/img/course-stem.svg", "stem", "nhap-mon-stem"),
        ("Computer Science", "Làm quen với tư duy thuật toán, lập trình trực quan và cách máy tính giải quyết vấn đề từng bước.", "/static/img/course-cs.svg", "computer", "ssss"),
        ("Toán tư duy & ứng dụng", "Xây dựng tư duy logic, kỹ năng giải quyết vấn đề và ứng dụng toán học vào các dự án STEM thực tế.", "/static/img/course-math.svg", "math", "toan-tu-duy"),
        ("Vật lý khám phá", "Khám phá điện, quang học, lực và năng lượng qua video thí nghiệm cùng bài tập thực hành.", "/static/img/course-physics.svg", "physics", "vat-ly-kham-pha"),
        ("Tiếng Anh học thuật", "Phát triển từ vựng, đọc hiểu và khả năng trình bày các ý tưởng khoa học bằng tiếng Anh.", "/static/img/course-english.svg", "english", "tieng-anh-hoc-thuat"),
    ]
    for title, description, thumbnail, category, slug in updates:
        db.execute("UPDATE courses SET title=?,description=?,thumbnail=?,category=? WHERE slug=?", (title, description, thumbnail, category, slug))


def ensure_course_curricula(db):
    curricula = {
        "toan-tu-duy": [
            ("Bài 1: Tỉ số và cách biểu diễn mối quan hệ", "Hiểu tỉ số qua hình ảnh và các tình huống quen thuộc.", "HpdMJaKaXXc", [("Tỉ số 2:3 biểu thị điều gì?", ["Hai đại lượng có quan hệ 2 phần và 3 phần", "Hai đại lượng luôn bằng nhau", "Tổng luôn bằng 3", "Không có ý nghĩa"], 0), ("Nêu một ví dụ sử dụng tỉ số trong đời sống.", None, None)]),
            ("Bài 2: Rút gọn tỉ số và phân số", "Vận dụng ước chung để đưa tỉ số về dạng đơn giản nhất.", "JWmCiZwoyMs", [("Tỉ số 6:9 rút gọn thành?", ["2:3", "3:2", "6:3", "1:9"], 0), ("Mô tả các bước em dùng để rút gọn tỉ số.", None, None)]),
            ("Bài 3: Diện tích tam giác trong thiết kế", "Khám phá công thức diện tích và ứng dụng vào bản vẽ.", "drDAnMhM_ic", [("Công thức diện tích tam giác là?", ["Đáy × chiều cao ÷ 2", "Đáy × chiều cao", "Cạnh × 3", "Đáy + chiều cao"], 0), ("Hãy đề xuất một vật thể có thể tính diện tích bằng tam giác.", None, None)]),
        ],
        "vat-ly-kham-pha": [
            ("Bài 1: Ma sát và chuyển động của vòng bi", "Quan sát cách vòng bi làm giảm ma sát trong máy móc.", "RihQOUNsN9c", [("Vai trò chính của vòng bi là gì?", ["Giảm ma sát", "Tăng nhiệt", "Ngắt điện", "Tạo ánh sáng"], 0), ("Kể tên một thiết bị có sử dụng vòng bi.", None, None)]),
            ("Bài 2: Lực, cân bằng và kết cấu", "Phân tích lực trong một công trình bằng bìa carton.", "O8AMJkqo2lw", [("Kết cấu vững cần điều gì?", ["Phân bố lực hợp lý", "Chỉ cần thật nặng", "Không cần thử nghiệm", "Chỉ dùng một vật liệu"], 0), ("Mô tả cách em sẽ kiểm tra độ bền của mô hình.", None, None)]),
            ("Bài 3: Quy trình thử nghiệm kỹ thuật", "Xác định vấn đề, tạo mẫu và cải tiến giải pháp.", "Zx2mwh-Jps0", [("Sau khi tạo mẫu, bước phù hợp là gì?", ["Thử nghiệm và cải tiến", "Dừng ngay", "Bỏ qua dữ liệu", "Chỉ trang trí"], 0), ("Vì sao kỹ sư cần thử nhiều phiên bản?", None, None)]),
        ],
        "tieng-anh-hoc-thuat": [
            ("Bài 1: Làm quen với môi trường học tiếng Anh", "Khám phá cách học từ vựng, nghe và tương tác bằng tiếng Anh.", "MX-PellL00s", [("Which skill uses your ears?", ["Listening", "Writing", "Reading", "Drawing"], 0), ("Write three English words about your school.", None, None)]),
            ("Bài 2: Daily life vocabulary", "Luyện từ vựng và nghe hiểu qua câu chuyện đời sống hằng ngày.", "DWM-0868Ocs", [("What does 'daily routine' mean?", ["Things you do every day", "A science experiment", "A math formula", "A computer game"], 0), ("Describe your morning routine in 3–5 English sentences.", None, None)]),
            ("Bài 3: Giới thiệu gia đình và bản thân", "Thực hành hội thoại cơ bản, phát âm và phản xạ nói.", "tay0FDrsZwg", [("Choose a family word.", ["Sister", "Triangle", "Voltage", "Algorithm"], 0), ("Introduce yourself and one family member in English.", None, None)]),
        ],
        "ssss": [
            ("Bài 1: Máy tính và chương trình", "Hiểu chương trình là tập hợp chỉ dẫn để máy tính thực hiện nhiệm vụ.", "FCMxA3m_Imc", [("A computer program is...", ["A set of instructions", "A physical cable", "Only a picture", "A battery"], 0), ("Nêu một việc em muốn máy tính tự động thực hiện.", None, None)]),
            ("Bài 2: Tạo hình ảnh và chuyển động bằng mã", "Làm quen với tọa độ, lệnh vẽ và hoạt ảnh.", "4VqHGULLA4o", [("Để tạo chuyển động, chương trình thường cần gì?", ["Thay đổi hình theo thời gian", "Tắt màn hình", "Không dùng lệnh", "Chỉ viết văn bản"], 0), ("Mô tả một hoạt ảnh đơn giản em muốn lập trình.", None, None)]),
            ("Bài 3: Thuật toán và giải quyết vấn đề", "Chia một nhiệm vụ lớn thành các bước rõ ràng và có thứ tự.", "nKIu9yen5nc", [("Thuật toán là gì?", ["Chuỗi bước giải quyết vấn đề", "Một linh kiện", "Một màu sắc", "Một loại pin"], 0), ("Viết thuật toán 4 bước để chuẩn bị cặp đi học.", None, None)]),
        ],
    }
    for slug, lessons in curricula.items():
        course = db.execute("SELECT id FROM courses WHERE slug=?", (slug,)).fetchone()
        if not course or db.execute("SELECT 1 FROM lessons WHERE course_id=? LIMIT 1", (course["id"],)).fetchone():
            continue
        for position, (title, description, video_id, questions) in enumerate(lessons, 1):
            db.execute("INSERT INTO lessons(course_id,title,description,video_id,position) VALUES(?,?,?,?,?)", (course["id"], title, description, video_id, position))
            lesson_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute("INSERT INTO quizzes(lesson_id,title,pass_percent) VALUES(?,?,70)", (lesson_id, f"Bài thực hành: {title}"))
            quiz_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            for qpos, (prompt, options, correct_index) in enumerate(questions, 1):
                qtype = "multiple_choice" if options else "text"
                db.execute("INSERT INTO questions(quiz_id,prompt,question_type,position) VALUES(?,?,?,?)", (quiz_id, prompt, qtype, qpos))
                question_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                if options:
                    db.executemany("INSERT INTO answer_options(question_id,label,is_correct) VALUES(?,?,?)", [(question_id, label, int(index == correct_index)) for index, label in enumerate(options)])


def import_docx_exercises(db):
    """Nạp hai bài thực hành từ '2 example exercises.docx' một lần."""
    version = db.execute("SELECT value FROM app_meta WHERE key='exercise_content_version'").fetchone()
    if version and version["value"] == "docx-v1":
        return
    quizzes = db.execute("SELECT q.id,q.lesson_id FROM quizzes q JOIN lessons l ON l.id=q.lesson_id WHERE l.course_id=1 ORDER BY l.position LIMIT 2").fetchall()
    if len(quizzes) < 2:
        return
    exercises = [
        {
            "title": "Bài thực hành 1: Embroidery art – Mạch thêu LED",
            "questions": [
                ("Quan sát mạch thêu LED trong hình. Mạch điện đã cho thuộc loại nào?", "multiple_choice", "/static/exercises/image1.jpeg", [("A. Mạch song song", 1), ("B. Mạch nối tiếp", 0), ("C. Mạch hỗn hợp", 0), ("D. Không có đáp án đúng", 0)]),
                ("LED hoạt động trong khoảng 1,8–3 V với dòng điện 10–20 mA. Hãy chọn dòng điện và điện trở phù hợp cho mỗi LED.", "multiple_choice", "/static/exercises/image2.jpeg", [("A. 10 mA, 180 Ω", 0), ("B. 20 mA, 90 Ω", 0), ("C. 10 mA, 300 Ω", 0), ("D. 20 mA, 150 Ω", 1)]),
                ("Tính điện trở tương đương của toàn mạch.", "multiple_choice", "/static/exercises/image3.jpeg", [("A. 36 Ω", 0), ("B. 18 Ω", 0), ("C. 60 Ω", 0), ("D. 30 Ω", 1)]),
                ("Theo ý kiến cá nhân, sản phẩm thêu nghệ thuật kết hợp mạch LED có ý nghĩa gì? Hãy liên hệ khoa học, nghệ thuật, công nghệ, toán học và xã hội.", "text", "/static/exercises/image4.jpeg", []),
            ],
        },
        {
            "title": "Bài thực hành 2: Terrarium và sự phát quang của thực phẩm",
            "questions": [
                ("Quan sát mô hình terrarium. Hãy mô tả vật liệu, cấu trúc và các công nghệ có thể dùng để chế tạo vỏ ngoài (in 3D, cắt laser CNC).", "text", "/static/exercises/image5.png", []),
                ("Hãy đề xuất quy trình thí nghiệm với lá húng chanh, nước hoặc ethanol 96%, bao gồm điều kiện ủ 37°C trong 2 giờ. Nêu biến độc lập, biến phụ thuộc và mẫu đối chứng.", "text", "/static/exercises/image7.png", []),
                ("Dựa vào sơ đồ, hãy giải thích vì sao mẫu ở nồng độ thấp và nồng độ cao có cường độ phát quang khác nhau dưới tia UV.", "text", "/static/exercises/image17.png", []),
                ("Quan sát các kết quả ở bước sóng 365 nm và 395 nm. Hãy so sánh hiện tượng phát quang của các mẫu thực phẩm/đồ uống và nêu một ứng dụng thực tế của phép quan sát này.", "text", "/static/exercises/image12.png", []),
            ],
        },
    ]
    for quiz, exercise in zip(quizzes, exercises):
        db.execute("UPDATE quizzes SET title=? WHERE id=?", (exercise["title"], quiz["id"]))
        db.execute("DELETE FROM questions WHERE quiz_id=?", (quiz["id"],))
        for position, (prompt, question_type, image_path, options) in enumerate(exercise["questions"], 1):
            db.execute("INSERT INTO questions(quiz_id,prompt,question_type,image_path,position) VALUES(?,?,?,?,?)",
                       (quiz["id"], prompt, question_type, image_path, position))
            question_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.executemany("INSERT INTO answer_options(question_id,label,is_correct) VALUES(?,?,?)",
                           [(question_id, label, correct) for label, correct in options])
    db.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES('exercise_content_version','docx-v1')")


@app.before_request
def ensure_database_and_csrf():
    init_db(seed=True)
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(24)
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        token = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
        if not token or not secrets.compare_digest(token, session["csrf_token"]):
            abort(400, "CSRF token không hợp lệ")


@app.context_processor
def template_context():
    return {"current_user": get_current_user(), "csrf_token": session.get("csrf_token")}


def get_current_user():
    if "current_user" not in g:
        uid = session.get("user_id")
        g.current_user = get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone() if uid else None
    return g.current_user


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not get_current_user():
            flash("Vui lòng đăng nhập để tiếp tục.", "warning")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def manager_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = get_current_user()
        if not user or user["role"] not in {"teacher", "admin"}:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def enrolled(user_id, course_id):
    return get_db().execute("SELECT 1 FROM enrollments WHERE user_id=? AND course_id=? AND status='approved'", (user_id, course_id)).fetchone() is not None


def can_access_course(user, course_id):
    return bool(user and (user["role"] in {"teacher", "admin"} or enrolled(user["id"], course_id)))


def lesson_is_unlocked(user_id, lesson):
    user = get_db().execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
    if user and user["role"] in {"teacher", "admin"}:
        return True
    if lesson["position"] == 1:
        return True
    previous = get_db().execute("SELECT id FROM lessons WHERE course_id=? AND position=?",
                                (lesson["course_id"], lesson["position"] - 1)).fetchone()
    progress = get_db().execute(
        "SELECT video_percent,quiz_passed FROM lesson_progress WHERE user_id=? AND lesson_id=?",
        (user_id, previous["id"])).fetchone()
    return bool(progress and progress["video_percent"] >= 75 and progress["quiz_passed"])


@app.get("/")
def home():
    courses = get_db().execute("""
        SELECT c.*,u.name teacher_name,COUNT(e.id) enrollment_count
        FROM courses c JOIN users u ON u.id=c.teacher_id
        LEFT JOIN enrollments e ON e.course_id=c.id AND e.status='approved' WHERE c.published=1
        GROUP BY c.id ORDER BY c.created_at DESC
    """).fetchall()
    return render_template("home.html", courses=courses)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name, email, password = request.form.get("name", "").strip(), request.form.get("email", "").strip().lower(), request.form.get("password", "")
        error = None
        if len(name) < 2: error = "Họ tên phải có ít nhất 2 ký tự."
        elif "@" not in email: error = "Email không hợp lệ."
        elif len(password) < 6: error = "Mật khẩu phải có ít nhất 6 ký tự."
        if not error:
            try:
                db = get_db()
                db.execute("INSERT INTO users(name,email,password_hash) VALUES(?,?,?)", (name, email, generate_password_hash(password)))
                db.commit()
                flash("Đăng ký thành công. Bạn có thể đăng nhập.", "success")
                return redirect(url_for("login"))
            except sqlite3.IntegrityError:
                error = "Email này đã được sử dụng."
        flash(error, "danger")
    return render_template("auth.html", mode="register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = get_db().execute("SELECT * FROM users WHERE email=?", (request.form.get("email", "").strip(),)).fetchone()
        if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
            get_db().execute("INSERT INTO activity_logs(user_id,activity_type,occurred_at) VALUES(?,'login',?)", (user["id"], local_timestamp()))
            get_db().commit()
            session.clear(); session["user_id"] = user["id"]; session["csrf_token"] = secrets.token_hex(24)
            flash(f"Chào mừng {user['name']}!", "success")
            target = request.args.get("next", "")
            return redirect(target if target.startswith("/") and not target.startswith("//") else url_for("home"))
        flash("Email hoặc mật khẩu không chính xác.", "danger")
    return render_template("auth.html", mode="login")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.get("/courses")
def courses():
    subject = request.args.get("subject", "all")
    if subject == "all":
        rows = get_db().execute("SELECT c.*,u.name teacher_name FROM courses c JOIN users u ON u.id=c.teacher_id WHERE published=1 ORDER BY c.id").fetchall()
    else:
        rows = get_db().execute("SELECT c.*,u.name teacher_name FROM courses c JOIN users u ON u.id=c.teacher_id WHERE published=1 AND c.category=? ORDER BY c.id", (subject,)).fetchall()
    return render_template("courses.html", courses=rows, subject=subject)


@app.get("/courses/<slug>")
def course_detail(slug):
    course = get_db().execute("SELECT c.*,u.name teacher_name FROM courses c JOIN users u ON u.id=c.teacher_id WHERE c.slug=?", (slug,)).fetchone()
    if not course: abort(404)
    lessons = get_db().execute("SELECT * FROM lessons WHERE course_id=? ORDER BY position", (course["id"],)).fetchall()
    user = get_current_user()
    application = get_db().execute("SELECT * FROM enrollments WHERE user_id=? AND course_id=?", (user["id"], course["id"])).fetchone() if user else None
    is_manager = bool(user and user["role"] in {"teacher", "admin"})
    is_enrolled = bool(application and application["status"] == "approved")
    has_access = is_manager or is_enrolled
    progress = {}
    if has_access:
        progress = {r["lesson_id"]: r for r in get_db().execute("SELECT * FROM lesson_progress WHERE user_id=?", (user["id"],)).fetchall()}
    return render_template("course_detail.html", course=course, lessons=lessons, is_enrolled=is_enrolled, is_manager=is_manager, has_access=has_access, application=application, progress=progress)


@app.route("/courses/<int:course_id>/apply", methods=["GET", "POST"])
@login_required
def apply_course(course_id):
    db = get_db()
    course = db.execute("SELECT * FROM courses WHERE id=? AND published=1", (course_id,)).fetchone()
    if not course: abort(404)
    existing = db.execute("SELECT * FROM enrollments WHERE user_id=? AND course_id=?", (get_current_user()["id"], course_id)).fetchone()
    if request.method == "POST":
        name = request.form.get("student_name", "").strip()
        preferred_time = request.form.get("preferred_time", "").strip()
        goal = request.form.get("learning_goal", "").strip()
        if len(name) < 2 or len(preferred_time) < 3 or len(goal) < 10:
            flash("Vui lòng nhập đầy đủ tên, thời gian học và mục tiêu ít nhất 10 ký tự.", "danger")
        elif existing and existing["status"] in {"pending", "approved"}:
            flash("Bạn đã gửi hồ sơ hoặc đã được duyệt khóa học này.", "warning")
            return redirect(url_for("course_detail", slug=course["slug"]))
        else:
            db.execute("""
              INSERT INTO enrollments(user_id,course_id,student_name,preferred_time,learning_goal,status)
              VALUES(?,?,?,?,?,'pending')
              ON CONFLICT(user_id,course_id) DO UPDATE SET student_name=excluded.student_name,
                preferred_time=excluded.preferred_time,learning_goal=excluded.learning_goal,status='pending',
                enrolled_at=CURRENT_TIMESTAMP,reviewed_at=NULL,reviewed_by=NULL,review_note=NULL
            """, (get_current_user()["id"], course_id, name, preferred_time, goal))
            db.commit(); flash("Đã nộp hồ sơ. Vui lòng chờ giáo viên hoặc quản lý xét duyệt.", "success")
            return redirect(url_for("course_detail", slug=course["slug"]))
    return render_template("course_application.html", course=course, existing=existing)


@app.get("/my-courses")
@login_required
def my_courses():
    if get_current_user()["role"] in {"teacher", "admin"}:
        return redirect(url_for("manage"))
    rows = get_db().execute("""
        SELECT c.*,COUNT(l.id) lesson_count,
          COALESCE(SUM(CASE WHEN p.video_percent>=75 AND p.quiz_passed=1 THEN 1 ELSE 0 END),0) completed_count
        FROM enrollments e JOIN courses c ON c.id=e.course_id
        LEFT JOIN lessons l ON l.course_id=c.id
        LEFT JOIN lesson_progress p ON p.lesson_id=l.id AND p.user_id=e.user_id
        WHERE e.user_id=? AND e.status='approved' GROUP BY c.id
    """, (get_current_user()["id"],)).fetchall()
    return render_template("my_courses.html", courses=rows)


@app.get("/learn/<int:lesson_id>")
@login_required
def learn(lesson_id):
    lesson = get_db().execute("SELECT l.*,c.title course_title,c.slug FROM lessons l JOIN courses c ON c.id=l.course_id WHERE l.id=?", (lesson_id,)).fetchone()
    if not lesson: abort(404)
    user = get_current_user()
    if not can_access_course(user, lesson["course_id"]): abort(403)
    if not lesson_is_unlocked(user["id"], lesson):
        flash("Bạn cần xem ít nhất 75% video và đạt bài kiểm tra của bài trước.", "warning")
        return redirect(url_for("course_detail", slug=lesson["slug"]))
    get_db().execute("INSERT INTO activity_logs(user_id,activity_type,lesson_id,occurred_at) VALUES(?,'lesson_access',?,?)", (user["id"], lesson_id, local_timestamp()))
    get_db().commit()
    progress = get_db().execute("SELECT * FROM lesson_progress WHERE user_id=? AND lesson_id=?", (user["id"], lesson_id)).fetchone()
    quiz = get_db().execute("SELECT * FROM quizzes WHERE lesson_id=?", (lesson_id,)).fetchone()
    latest_attempt = get_db().execute("SELECT * FROM quiz_attempts WHERE user_id=? AND quiz_id=? ORDER BY id DESC LIMIT 1", (user["id"], quiz["id"])).fetchone() if quiz else None
    return render_template("learn.html", lesson=lesson, progress=progress, quiz=quiz, latest_attempt=latest_attempt)


@app.post("/api/lessons/<int:lesson_id>/progress")
@login_required
def save_progress(lesson_id):
    lesson = get_db().execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
    user = get_current_user()
    if not lesson or not can_access_course(user, lesson["course_id"]) or not lesson_is_unlocked(user["id"], lesson): abort(403)
    data = request.get_json(silent=True) or {}
    try: percent = max(0.0, min(100.0, float(data.get("percent", 0))))
    except (TypeError, ValueError): abort(400)
    db = get_db()
    db.execute("""
      INSERT INTO lesson_progress(user_id,lesson_id,video_percent) VALUES(?,?,?)
      ON CONFLICT(user_id,lesson_id) DO UPDATE SET video_percent=MAX(video_percent,excluded.video_percent),updated_at=CURRENT_TIMESTAMP
    """, (user["id"], lesson_id, percent))
    db.execute("UPDATE lesson_progress SET completed_at=CASE WHEN video_percent>=75 AND quiz_passed=1 THEN COALESCE(completed_at,CURRENT_TIMESTAMP) ELSE completed_at END WHERE user_id=? AND lesson_id=?", (user["id"], lesson_id))
    db.commit()
    saved = db.execute("SELECT * FROM lesson_progress WHERE user_id=? AND lesson_id=?", (user["id"], lesson_id)).fetchone()
    return jsonify(percent=round(saved["video_percent"], 1), eligible=saved["video_percent"] >= 75, completed=bool(saved["completed_at"]))


@app.route("/quiz/<int:quiz_id>", methods=["GET", "POST"])
@login_required
def quiz(quiz_id):
    quiz_row = get_db().execute("SELECT q.*,l.course_id,l.id lesson_id,l.title lesson_title FROM quizzes q JOIN lessons l ON l.id=q.lesson_id WHERE q.id=?", (quiz_id,)).fetchone()
    user = get_current_user()
    if not quiz_row or not can_access_course(user, quiz_row["course_id"]): abort(403)
    progress = get_db().execute("SELECT * FROM lesson_progress WHERE user_id=? AND lesson_id=?", (user["id"], quiz_row["lesson_id"])).fetchone()
    if user["role"] == "student" and (not progress or progress["video_percent"] < 75):
        flash("Bạn phải xem ít nhất 75% video trước khi làm bài kiểm tra.", "warning")
        return redirect(url_for("learn", lesson_id=quiz_row["lesson_id"]))
    questions = get_db().execute("SELECT * FROM questions WHERE quiz_id=? ORDER BY position", (quiz_id,)).fetchall()
    options = {q["id"]: get_db().execute("SELECT id,label FROM answer_options WHERE question_id=?", (q["id"],)).fetchall() for q in questions}
    if request.method == "POST":
        db = get_db()
        db.execute("INSERT INTO quiz_attempts(user_id,quiz_id,score,passed,status) VALUES(?,?,0,0,'pending_review')", (user["id"], quiz_id))
        attempt_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        for q in questions:
            option_id = request.form.get(f"question_{q['id']}") if q["question_type"] == "multiple_choice" else None
            answer_text = request.form.get(f"question_{q['id']}_text", "").strip() if q["question_type"] == "text" else None
            db.execute("INSERT INTO student_answers(attempt_id,question_id,option_id,answer_text) VALUES(?,?,?,?)",
                       (attempt_id, q["id"], option_id, answer_text))
        db.commit()
        flash("Đã nộp bài. Bài làm đang chờ giảng viên chấm.", "success")
        return redirect(url_for("learn", lesson_id=quiz_row["lesson_id"]))
    latest_attempt = get_db().execute("SELECT * FROM quiz_attempts WHERE user_id=? AND quiz_id=? ORDER BY id DESC LIMIT 1", (user["id"], quiz_id)).fetchone()
    return render_template("quiz.html", quiz=quiz_row, questions=questions, options=options, latest_attempt=latest_attempt)


@app.get("/manage")
@manager_required
def manage():
    courses = get_db().execute("""
      SELECT c.id,c.title,c.slug,COUNT(DISTINCT e.id) student_count,COUNT(DISTINCT l.id) lesson_count
      FROM courses c LEFT JOIN enrollments e ON e.course_id=c.id AND e.status='approved' LEFT JOIN lessons l ON l.course_id=c.id
      GROUP BY c.id ORDER BY c.created_at DESC
    """).fetchall()
    applications = get_db().execute("""
      SELECT e.*,u.email,c.title course_title FROM enrollments e
      JOIN users u ON u.id=e.user_id JOIN courses c ON c.id=e.course_id
      WHERE e.status='pending' ORDER BY e.enrolled_at
    """).fetchall()
    submissions = get_db().execute("""
      SELECT a.id,a.submitted_at,u.name student_name,u.email,q.title quiz_title,c.title course_title
      FROM quiz_attempts a JOIN users u ON u.id=a.user_id JOIN quizzes q ON q.id=a.quiz_id
      JOIN lessons l ON l.id=q.lesson_id JOIN courses c ON c.id=l.course_id
      WHERE a.status='pending_review' ORDER BY a.submitted_at
    """).fetchall()
    students = get_db().execute("""
      SELECT u.id,u.name,u.email,COUNT(DISTINCT CASE WHEN e.status='approved' THEN e.course_id END) course_count,
       MAX(a.occurred_at) last_activity
      FROM users u LEFT JOIN enrollments e ON e.user_id=u.id
      LEFT JOIN activity_logs a ON a.user_id=u.id WHERE u.role='student'
      GROUP BY u.id ORDER BY u.name
    """).fetchall()
    return render_template("manage.html", courses=courses, applications=applications, submissions=submissions, students=students)


@app.post("/manage/applications/<int:application_id>/<decision>")
@manager_required
def review_application(application_id, decision):
    if decision not in {"approved", "rejected"}: abort(400)
    db = get_db()
    application = db.execute("SELECT * FROM enrollments WHERE id=? AND status='pending'", (application_id,)).fetchone()
    if not application: abort(404)
    db.execute("UPDATE enrollments SET status=?,reviewed_at=CURRENT_TIMESTAMP,reviewed_by=?,review_note=? WHERE id=?",
               (decision, get_current_user()["id"], request.form.get("review_note", "").strip(), application_id))
    db.commit()
    flash("Đã duyệt hồ sơ." if decision == "approved" else "Đã từ chối hồ sơ.", "success" if decision == "approved" else "warning")
    return redirect(url_for("manage"))


@app.route("/manage/submissions/<int:attempt_id>", methods=["GET", "POST"])
@manager_required
def grade_submission(attempt_id):
    db = get_db()
    attempt = db.execute("""
      SELECT a.*,u.name student_name,u.email,q.title quiz_title,q.pass_percent,l.id lesson_id,l.title lesson_title
      FROM quiz_attempts a JOIN users u ON u.id=a.user_id JOIN quizzes q ON q.id=a.quiz_id
      JOIN lessons l ON l.id=q.lesson_id WHERE a.id=?
    """, (attempt_id,)).fetchone()
    if not attempt: abort(404)
    answers = db.execute("""
      SELECT sa.*,q.prompt,q.question_type,q.image_path,ao.label selected_label,
       (SELECT GROUP_CONCAT(label, ' / ') FROM answer_options WHERE question_id=q.id AND is_correct=1) expected_answer
      FROM student_answers sa JOIN questions q ON q.id=sa.question_id
      LEFT JOIN answer_options ao ON ao.id=sa.option_id WHERE sa.attempt_id=? ORDER BY q.position
    """, (attempt_id,)).fetchall()
    if request.method == "POST":
        try: score = float(request.form.get("score", ""))
        except ValueError: score = -1
        if not 0 <= score <= 100:
            flash("Điểm phải nằm trong khoảng 0–100.", "danger")
        else:
            passed = score >= attempt["pass_percent"]
            db.execute("UPDATE quiz_attempts SET score=?,passed=?,status='graded',feedback=?,graded_by=?,graded_at=CURRENT_TIMESTAMP WHERE id=?",
                       (score, int(passed), request.form.get("feedback", "").strip(), get_current_user()["id"], attempt_id))
            db.execute("INSERT INTO lesson_progress(user_id,lesson_id,quiz_passed) VALUES(?,?,?) ON CONFLICT(user_id,lesson_id) DO UPDATE SET quiz_passed=excluded.quiz_passed,completed_at=CASE WHEN video_percent>=75 AND excluded.quiz_passed=1 THEN COALESCE(completed_at,CURRENT_TIMESTAMP) ELSE completed_at END,updated_at=CURRENT_TIMESTAMP",
                       (attempt["user_id"], attempt["lesson_id"], int(passed)))
            db.commit(); flash("Đã lưu điểm và nhận xét.", "success")
            return redirect(url_for("student_detail", user_id=attempt["user_id"]))
    return render_template("grade_submission.html", attempt=attempt, answers=answers)


@app.get("/manage/students/<int:user_id>")
@manager_required
def student_detail(user_id):
    db = get_db()
    student = db.execute("SELECT * FROM users WHERE id=? AND role='student'", (user_id,)).fetchone()
    if not student: abort(404)
    applications = db.execute("""
      SELECT e.*,c.title course_title FROM enrollments e JOIN courses c ON c.id=e.course_id
      WHERE e.user_id=? ORDER BY e.enrolled_at DESC
    """, (user_id,)).fetchall()
    activities = db.execute("""
      SELECT a.*,l.title lesson_title FROM activity_logs a LEFT JOIN lessons l ON l.id=a.lesson_id
      WHERE a.user_id=? ORDER BY a.occurred_at DESC LIMIT 200
    """, (user_id,)).fetchall()
    attempts = db.execute("""
      SELECT a.*,q.title quiz_title FROM quiz_attempts a JOIN quizzes q ON q.id=a.quiz_id
      WHERE a.user_id=? ORDER BY a.submitted_at DESC
    """, (user_id,)).fetchall()
    return render_template("student_detail.html", student=student, applications=applications, activities=activities, attempts=attempts)


@app.route("/manage/courses/new", methods=["GET", "POST"])
@manager_required
def create_course():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        slug = request.form.get("slug", "").strip().lower()
        description = request.form.get("description", "").strip()
        if not title or not slug or not description or not all(c.isalnum() or c == "-" for c in slug):
            flash("Vui lòng nhập đủ dữ liệu; slug chỉ gồm chữ, số và dấu gạch ngang.", "danger")
        else:
            try:
                db = get_db()
                db.execute("INSERT INTO courses(title,slug,description,thumbnail,teacher_id) VALUES(?,?,?,?,?)",
                           (title, slug, description, request.form.get("thumbnail") or "/static/img/courses-1.jpg", get_current_user()["id"]))
                db.commit(); flash("Đã tạo khóa học.", "success")
                return redirect(url_for("manage"))
            except sqlite3.IntegrityError:
                flash("Slug đã tồn tại.", "danger")
    return render_template("manage_form.html", kind="course")


@app.route("/manage/courses/<int:course_id>/lessons/new", methods=["GET", "POST"])
@manager_required
def create_lesson(course_id):
    course = get_db().execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
    if not course: abort(404)
    if request.method == "POST":
        title, video_id = request.form.get("title", "").strip(), request.form.get("video_id", "").strip()
        if not title or not video_id:
            flash("Tiêu đề và YouTube Video ID là bắt buộc.", "danger")
        else:
            db = get_db()
            position = db.execute("SELECT COALESCE(MAX(position),0)+1 n FROM lessons WHERE course_id=?", (course_id,)).fetchone()["n"]
            db.execute("INSERT INTO lessons(course_id,title,description,video_id,position) VALUES(?,?,?,?,?)",
                       (course_id, title, request.form.get("description", "").strip(), video_id, position))
            lesson_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute("INSERT INTO quizzes(lesson_id,title,pass_percent) VALUES(?,?,?)",
                       (lesson_id, f"Bài kiểm tra: {title}", int(request.form.get("pass_percent", 70))))
            db.commit(); flash("Đã thêm bài học và bài kiểm tra.", "success")
            return redirect(url_for("manage_course", course_id=course_id))
    return render_template("manage_form.html", kind="lesson", course=course)


@app.route("/manage/lessons/<int:lesson_id>/questions/new", methods=["GET", "POST"])
@manager_required
def create_question(lesson_id):
    lesson = get_db().execute("SELECT l.*,q.id quiz_id FROM lessons l JOIN quizzes q ON q.lesson_id=l.id WHERE l.id=?", (lesson_id,)).fetchone()
    if not lesson: abort(404)
    if request.method == "POST":
        prompt = request.form.get("prompt", "").strip()
        labels = [request.form.get(f"option_{i}", "").strip() for i in range(1, 5)]
        try: correct = int(request.form.get("correct", "0"))
        except ValueError: correct = 0
        if not prompt or any(not label for label in labels) or correct not in range(1, 5):
            flash("Nhập câu hỏi, đủ 4 đáp án và chọn đáp án đúng.", "danger")
        else:
            db = get_db()
            position = db.execute("SELECT COALESCE(MAX(position),0)+1 n FROM questions WHERE quiz_id=?", (lesson["quiz_id"],)).fetchone()["n"]
            db.execute("INSERT INTO questions(quiz_id,prompt,position) VALUES(?,?,?)", (lesson["quiz_id"], prompt, position))
            qid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.executemany("INSERT INTO answer_options(question_id,label,is_correct) VALUES(?,?,?)",
                           [(qid, label, int(i == correct)) for i, label in enumerate(labels, 1)])
            db.commit(); flash("Đã thêm câu hỏi.", "success")
            return redirect(url_for("manage_course", course_id=lesson["course_id"]))
    return render_template("manage_form.html", kind="question", lesson=lesson)


@app.get("/manage/courses/<int:course_id>")
@manager_required
def manage_course(course_id):
    course = get_db().execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
    if not course: abort(404)
    students = get_db().execute("""
      SELECT u.id,u.name,u.email,e.enrolled_at,COUNT(DISTINCT l.id) total_lessons,
       COUNT(DISTINCT CASE WHEN p.video_percent>=75 AND p.quiz_passed=1 THEN l.id END) completed_lessons,
       COALESCE(MAX(p.video_percent),0) highest_video_percent,
       MAX(CASE WHEN p.video_percent>=75 AND p.quiz_passed=1 THEN l.position END) last_position
      FROM enrollments e JOIN users u ON u.id=e.user_id
      LEFT JOIN lessons l ON l.course_id=e.course_id
      LEFT JOIN lesson_progress p ON p.lesson_id=l.id AND p.user_id=u.id
      WHERE e.course_id=? AND e.status='approved' GROUP BY u.id ORDER BY u.name
    """, (course_id,)).fetchall()
    lessons = get_db().execute("""
      SELECT l.*,q.id quiz_id,COUNT(questions.id) question_count FROM lessons l
      LEFT JOIN quizzes q ON q.lesson_id=l.id LEFT JOIN questions ON questions.quiz_id=q.id
      WHERE l.course_id=? GROUP BY l.id ORDER BY l.position
    """, (course_id,)).fetchall()
    return render_template("manage_course.html", course=course, students=students, lessons=lessons)


@app.errorhandler(403)
def forbidden(_error): return render_template("error.html", code=403, message="Bạn không có quyền truy cập nội dung này."), 403


@app.errorhandler(404)
def not_found(_error): return render_template("error.html", code=404, message="Không tìm thấy nội dung."), 404


@app.get("/health")
def health():
    return {"status": "ok"}


if __name__ == "__main__":
    app.run(debug=True)
