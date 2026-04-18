import os
from flask import Flask, request, jsonify, session, send_from_directory
from flask_sqlalchemy import SQLAlchemy
from flask_bcrypt import Bcrypt
from flask_cors import CORS
from datetime import datetime, timedelta
from functools import wraps
import requests, random, html as html_lib

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ═══════════════════════════════════════════════════════════════
#  APP SETUP
# ═══════════════════════════════════════════════════════════════
app = Flask(__name__)
CORS(app, supports_credentials=True,
     origins=["http://localhost:5000", "http://127.0.0.1:5000", "http://localhost:5500", "http://127.0.0.1:5500", "null"])

app.config['SECRET_KEY']                  = os.environ.get('SECRET_KEY', 'mindflex_secret_change_in_production')
app.config['SQLALCHEMY_DATABASE_URI']     = os.environ.get('SQLALCHEMY_DATABASE_URI', 'sqlite:///mindflex.db')
app.config['LLM_API_KEY']                 = os.environ.get('LLM_API_KEY')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['PERMANENT_SESSION_LIFETIME']  = timedelta(days=7)
app.config['SESSION_COOKIE_SAMESITE']    = 'Lax'
app.config['SESSION_COOKIE_SECURE']      = os.environ.get('SESSION_COOKIE_SECURE', 'False').lower() in ('1', 'true', 'yes')

db     = SQLAlchemy(app)
bcrypt = Bcrypt(app)


# ═══════════════════════════════════════════════════════════════
#  MODELS
# ═══════════════════════════════════════════════════════════════

class User(db.Model):
    __tablename__   = 'users'
    id              = db.Column(db.Integer, primary_key=True)
    username        = db.Column(db.String(80), unique=True, nullable=False)
    password_hash   = db.Column(db.String(200), nullable=False)
    xp              = db.Column(db.Integer, default=0)
    level           = db.Column(db.Integer, default=1)
    streak          = db.Column(db.Integer, default=0)
    best_streak     = db.Column(db.Integer, default=0)
    quizzes_taken   = db.Column(db.Integer, default=0)
    correct_total   = db.Column(db.Integer, default=0)
    questions_total = db.Column(db.Integer, default=0)
    joined_at       = db.Column(db.DateTime, default=datetime.utcnow)

    interests    = db.relationship('UserInterest',   backref='user', lazy=True, cascade='all, delete')
    quiz_results = db.relationship('QuizResult',     backref='user', lazy=True, cascade='all, delete')
    activity     = db.relationship('WeeklyActivity', backref='user', lazy=True, cascade='all, delete')

    def to_dict(self):
        acc = round((self.correct_total / self.questions_total) * 100, 1) if self.questions_total else 0
        return {
            'id':               self.id,
            'username':         self.username,
            'xp':               self.xp,
            'level':            self.level,
            'streak':           self.streak,
            'best_streak':      self.best_streak,
            'quizzes_taken':    self.quizzes_taken,
            'correct_total':    self.correct_total,
            'questions_total':  self.questions_total,
            'overall_accuracy': acc,
            'joined_at':        self.joined_at.isoformat(),
            'interests':        [i.interest for i in self.interests],
        }


class UserInterest(db.Model):
    __tablename__ = 'user_interests'
    id      = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    interest = db.Column(db.String(100), nullable=False)


class QuizResult(db.Model):
    __tablename__   = 'quiz_results'
    id              = db.Column(db.Integer, primary_key=True)
    user_id         = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    topic           = db.Column(db.String(100), nullable=False)
    score           = db.Column(db.Integer, nullable=False)
    total_questions = db.Column(db.Integer, nullable=False)
    xp_earned       = db.Column(db.Integer, nullable=False)
    streak          = db.Column(db.Integer, default=0)
    accuracy        = db.Column(db.Float,   default=0.0)
    played_at       = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id, 'topic': self.topic,
            'score': self.score, 'total_questions': self.total_questions,
            'xp_earned': self.xp_earned, 'streak': self.streak,
            'accuracy': self.accuracy, 'played_at': self.played_at.isoformat(),
        }


class WeeklyActivity(db.Model):
    __tablename__ = 'weekly_activity'
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    day_index  = db.Column(db.Integer, nullable=False)  # 0=Mon 6=Sun
    count      = db.Column(db.Integer, default=0)
    week_start = db.Column(db.Date, nullable=False)


class CachedQuestion(db.Model):
    """Questions fetched from Open Trivia DB, stored for offline fallback."""
    __tablename__  = 'cached_questions'
    id             = db.Column(db.Integer, primary_key=True)
    question_text  = db.Column(db.Text, unique=True, nullable=False)
    option_a       = db.Column(db.String(400))
    option_b       = db.Column(db.String(400))
    option_c       = db.Column(db.String(400))
    option_d       = db.Column(db.String(400))
    correct_index  = db.Column(db.Integer)
    topic          = db.Column(db.String(100))
    difficulty     = db.Column(db.String(20))
    hint           = db.Column(db.String(300))
    cached_at      = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        xp_map = {'Easy': 10, 'Medium': 15, 'Hard': 25}
        return {
            'q':          self.question_text,
            'options':    [self.option_a, self.option_b, self.option_c, self.option_d],
            'answer':     self.correct_index,
            'difficulty': self.difficulty,
            'xp':         xp_map.get(self.difficulty, 15),
            'hint':       self.hint or 'Think carefully!',
            'source':     'cached',
        }


# ═══════════════════════════════════════════════════════════════
#  HELPERS
# ═══════════════════════════════════════════════════════════════

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('user_id'):
            return jsonify({'error': 'Not logged in'}), 401
        return f(*args, **kwargs)
    return decorated

def get_current_user():
    return User.query.get(session.get('user_id'))

def get_week_start():
    today = datetime.utcnow().date()
    return today - timedelta(days=today.weekday())


# ═══════════════════════════════════════════════════════════════
#  OPEN TRIVIA DB
# ═══════════════════════════════════════════════════════════════

OPENTDB_MAP = {
    'Puzzle':           {'category': 9,  'difficulty': 'easy'},
    'Math':             {'category': 19, 'difficulty': 'medium'},
    'Riddle':           {'category': 9,  'difficulty': 'hard'},
    'Memory':           {'category': 17, 'difficulty': 'easy'},
    'Logic':            {'category': 18, 'difficulty': 'medium'},
    'Lateral Thinking': {'category': 9,  'difficulty': 'medium'},
}

def fetch_opentdb(topic, amount=5):
    cfg = OPENTDB_MAP.get(topic, {'category': 9, 'difficulty': 'medium'})
    url = (f"https://opentdb.com/api.php?amount={amount}"
           f"&category={cfg['category']}&difficulty={cfg['difficulty']}&type=multiple")
    try:
        resp = requests.get(url, timeout=5)
        data = resp.json()
    except Exception as e:
        print(f"[OpenTDB] Fetch failed: {e}")
        return None

    if data.get('response_code') != 0 or not data.get('results'):
        print(f"[OpenTDB] Bad response_code: {data.get('response_code')}")
        return None

    result = []
    for item in data['results']:
        q       = html_lib.unescape(item['question'])
        correct = html_lib.unescape(item['correct_answer'])
        wrongs  = [html_lib.unescape(a) for a in item['incorrect_answers']]
        opts    = wrongs + [correct]
        random.shuffle(opts)
        idx     = opts.index(correct)
        diff    = item['difficulty'].capitalize()
        hint    = f"Category: {html_lib.unescape(item['category'])}"

        result.append({
            'q': q, 'options': opts, 'answer': idx,
            'difficulty': diff,
            'xp': {'easy': 10, 'medium': 15, 'hard': 25}.get(item['difficulty'], 15),
            'hint': hint, 'source': 'opentdb',
        })

        # Cache to DB
        try:
            if not CachedQuestion.query.filter_by(question_text=q).first():
                db.session.add(CachedQuestion(
                    question_text=q, option_a=opts[0], option_b=opts[1],
                    option_c=opts[2] if len(opts)>2 else '',
                    option_d=opts[3] if len(opts)>3 else '',
                    correct_index=idx, topic=topic, difficulty=diff, hint=hint,
                ))
            db.session.commit()
        except:
            db.session.rollback()

    return result


def get_cached(topic, amount=5):
    qs = CachedQuestion.query.filter_by(topic=topic)\
                             .order_by(db.func.random()).limit(amount).all()
    return [q.to_dict() for q in qs]


# ═══════════════════════════════════════════════════════════════
#  AUTH ROUTES
# ═══════════════════════════════════════════════════════════════

@app.route('/api/register', methods=['POST'])
def register():
    d  = request.get_json()
    un = (d.get('username') or '').strip()
    pw = (d.get('password') or '').strip()

    if not un or not pw:       return jsonify({'error': 'Username and password required'}), 400
    if len(un) < 3:            return jsonify({'error': 'Username must be 3+ characters'}), 400
    if len(pw) < 4:            return jsonify({'error': 'Password must be 4+ characters'}), 400
    if User.query.filter_by(username=un).first():
                               return jsonify({'error': 'Username already taken'}), 409

    user = User(username=un, password_hash=bcrypt.generate_password_hash(pw).decode('utf-8'))
    db.session.add(user)
    db.session.commit()
    session.permanent  = True
    session['user_id'] = user.id
    return jsonify({'message': 'Registered', 'user': user.to_dict()}), 201


@app.route('/api/login', methods=['POST'])
def login():
    d  = request.get_json()
    un = (d.get('username') or '').strip()
    pw = (d.get('password') or '').strip()

    if not un or not pw:
        return jsonify({'error': 'Username and password required'}), 400

    user = User.query.filter_by(username=un).first()
    if not user or not bcrypt.check_password_hash(user.password_hash, pw):
        return jsonify({'error': 'Invalid credentials'}), 401

    session.permanent  = True
    session['user_id'] = user.id
    return jsonify({'message': 'Logged in', 'user': user.to_dict()}), 200


@app.route('/api/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({'message': 'Logged out'}), 200


@app.route('/api/me', methods=['GET'])
@login_required
def me():
    return jsonify({'user': get_current_user().to_dict()}), 200


# ═══════════════════════════════════════════════════════════════
#  INTERESTS
# ═══════════════════════════════════════════════════════════════

@app.route('/api/interests', methods=['POST'])
@login_required
def save_interests():
    interests = request.get_json().get('interests', [])
    user      = get_current_user()
    if not interests:
        return jsonify({'error': 'Select at least one interest'}), 400
    UserInterest.query.filter_by(user_id=user.id).delete()
    for i in interests:
        db.session.add(UserInterest(user_id=user.id, interest=i.strip()))
    db.session.commit()
    return jsonify({'message': 'Interests saved', 'interests': interests}), 200


@app.route('/api/interests', methods=['GET'])
@login_required
def get_interests():
    user = get_current_user()
    return jsonify({'interests': [i.interest for i in user.interests]}), 200


# ═══════════════════════════════════════════════════════════════
#  QUESTIONS  ← OpenTDB + cache fallback
# ═══════════════════════════════════════════════════════════════

@app.route('/api/questions', methods=['GET'])
@login_required
def get_questions():
    topic  = request.args.get('topic', 'Math')
    amount = min(int(request.args.get('amount', 5)), 20)

    # 1st: Open Trivia DB
    questions = fetch_opentdb(topic, amount)
    if questions:
        return jsonify({'questions': questions, 'topic': topic, 'source': 'opentdb'}), 200

    # 2nd: our local cache
    questions = get_cached(topic, amount)
    if questions:
        return jsonify({'questions': questions, 'topic': topic, 'source': 'cache'}), 200

    # 3rd: let frontend use its own hardcoded questions
    return jsonify({'questions': [], 'topic': topic, 'source': 'none'}), 200


# ═══════════════════════════════════════════════════════════════
#  QUIZ SUBMIT
# ═══════════════════════════════════════════════════════════════

@app.route('/api/quiz/submit', methods=['POST'])
@login_required
def submit_quiz():
    d               = request.get_json()
    topic           = d.get('topic', 'Unknown')
    score           = int(d.get('score', 0))
    total_questions = int(d.get('total_questions', 5))
    xp_earned       = int(d.get('xp_earned', 0))
    streak          = int(d.get('streak', 0))
    user            = get_current_user()
    accuracy        = round((score / total_questions) * 100, 1) if total_questions else 0

    # Save quiz result
    result = QuizResult(user_id=user.id, topic=topic, score=score,
                        total_questions=total_questions, xp_earned=xp_earned,
                        streak=streak, accuracy=accuracy)
    db.session.add(result)

    # Update user stats
    user.xp              += xp_earned
    user.level            = (user.xp // 100) + 1
    user.quizzes_taken   += 1
    user.correct_total   += score
    user.questions_total += total_questions
    if streak > user.best_streak:
        user.best_streak = streak
    user.streak = streak

    # Weekly activity
    week_start = get_week_start()
    day_index  = datetime.utcnow().weekday()
    act = WeeklyActivity.query.filter_by(
        user_id=user.id, day_index=day_index, week_start=week_start).first()
    if act:
        act.count += 1
    else:
        db.session.add(WeeklyActivity(user_id=user.id, day_index=day_index,
                                      week_start=week_start, count=1))
    db.session.commit()

    return jsonify({'message': 'Quiz saved', 'result': result.to_dict(), 'user': user.to_dict()}), 201


# ═══════════════════════════════════════════════════════════════
#  PROGRESS
# ═══════════════════════════════════════════════════════════════

@app.route('/api/progress', methods=['GET'])
@login_required
def get_progress():
    user       = get_current_user()
    week_start = get_week_start()

    acts   = WeeklyActivity.query.filter_by(user_id=user.id, week_start=week_start).all()
    weekly = [0] * 7
    for a in acts:
        weekly[a.day_index] = a.count

    results   = QuizResult.query.filter_by(user_id=user.id).all()
    topic_map = {}
    for r in results:
        topic_map.setdefault(r.topic, {'total_acc': 0, 'count': 0})
        topic_map[r.topic]['total_acc'] += r.accuracy
        topic_map[r.topic]['count']     += 1

    topic_stats = {
        t: {'accuracy': round(v['total_acc']/v['count'],1), 'played': v['count']}
        for t, v in topic_map.items()
    }

    return jsonify({
        'xp':               user.xp,
        'level':            user.level,
        'streak':           user.streak,
        'best_streak':      user.best_streak,
        'quizzes_taken':    user.quizzes_taken,
        'correct_total':    user.correct_total,
        'questions_total':  user.questions_total,
        'overall_accuracy': user.to_dict()['overall_accuracy'],
        'weekly_activity':  weekly,
        'topic_stats':      topic_stats,
        'interests':        [i.interest for i in user.interests],
        'joined_at':        user.joined_at.isoformat(),
    }), 200


# ═══════════════════════════════════════════════════════════════
#  PROFILE
# ═══════════════════════════════════════════════════════════════

@app.route('/api/profile', methods=['GET'])
@login_required
def get_profile():
    return jsonify({'user': get_current_user().to_dict()}), 200


@app.route('/api/profile/password', methods=['PUT'])
@login_required
def change_password():
    d    = request.get_json()
    user = get_current_user()
    if not bcrypt.check_password_hash(user.password_hash, d.get('old_password','')):
        return jsonify({'error': 'Current password incorrect'}), 401
    new_pw = d.get('new_password','')
    if len(new_pw) < 4:
        return jsonify({'error': 'Password must be 4+ characters'}), 400
    user.password_hash = bcrypt.generate_password_hash(new_pw).decode('utf-8')
    db.session.commit()
    return jsonify({'message': 'Password updated'}), 200


# ═══════════════════════════════════════════════════════════════
#  LEADERBOARD
# ═══════════════════════════════════════════════════════════════

@app.route('/api/leaderboard', methods=['GET'])
def leaderboard():
    top = User.query.order_by(User.xp.desc()).limit(10).all()
    return jsonify({'leaderboard': [
        {'rank': i+1, 'username': u.username, 'xp': u.xp,
         'level': u.level, 'streak': u.best_streak}
        for i, u in enumerate(top)
    ]}), 200


# ═══════════════════════════════════════════════════════════════
#  QUIZ HISTORY
# ═══════════════════════════════════════════════════════════════

@app.route('/api/quiz/history', methods=['GET'])
@login_required
def quiz_history():
    user    = get_current_user()
    results = QuizResult.query.filter_by(user_id=user.id)\
                              .order_by(QuizResult.played_at.desc()).all()
    return jsonify({'results': [r.to_dict() for r in results]}), 200



ROOT_DIR = os.path.abspath(os.path.join(app.root_path, '..'))

@app.route('/')
def serve_index():
    return send_from_directory(ROOT_DIR, 'splash.html')

@app.route('/<path:path>')
def serve_static(path):
    if path.startswith('api/'):
        return jsonify({'error': 'API endpoint not found'}), 404
    return send_from_directory(ROOT_DIR, path)


# ═══════════════════════════════════════════════════════════════════════
#  RUN
# ═══════════════════════════════════════════════════════════════
if __name__ == '__main__':
    with app.app_context():
        db.create_all()
        print("✅ Database ready")
    app.run(debug=True, port=5000)