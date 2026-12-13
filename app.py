from flask import Flask, render_template, request, session, redirect, url_for
import sqlite3
import json
from pathlib import Path

app = Flask(__name__)
app.secret_key = "replace-with-a-random-secret"
app.config["SESSION_PERMANENT"] = False

def load_quiz_data():
    json_path = Path(__file__).resolve().parent / "quizzes.json"

    try:
        with open(json_path, "r", encoding="utf-8") as file:
            data = json.load(file)

        quizzes = data["quizzes"]
        practice = data["practice"]
        aliases = data["aliases"]

        for alias, original in aliases.items():
            quizzes[alias] = quizzes[original]
            practice[alias] = practice[original]

        return quizzes, practice

    except FileNotFoundError as exc:
        raise RuntimeError(f"Required data file not found: {json_path}") from exc

    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Invalid JSON in quizzes.json at line {exc.lineno}, "
            f"column {exc.colno}: {exc.msg}"
        ) from exc

    except KeyError as exc:
        raise RuntimeError(
            f"Missing section or alias target in quizzes.json: {exc}"
        ) from exc

@app.route("/service-worker.js")
def service_worker():
    response = app.send_static_file("service-worker.js")
    response.headers["Service-Worker-Allowed"] = "/"
    return response


QUIZZES, PRACTICE = load_quiz_data()



def init_db():
    conn = sqlite3.connect("quiz_history.db")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS quiz_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_name TEXT NOT NULL,
            roll_number TEXT NOT NULL,
            course TEXT NOT NULL,
            score INTEGER NOT NULL,
            total_questions INTEGER NOT NULL,
            percentage REAL NOT NULL,
            attempted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS quiz_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            roll_number TEXT NOT NULL,
            course TEXT NOT NULL,
            results_json TEXT NOT NULL,
            attempted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()


init_db()
# Process submitted answers and calculate score
@app.route("/quiz/<course>/submit", methods=["POST"])

def submit_quiz(course):
    questions = QUIZZES.get(course)

    if questions is None:
        return "Course not found", 404

    correct_count = 0
    unit_stats = {}
    results = []

    for q in questions:
        selected = request.form.get(q["id"])

        valid_selection = (
            selected is not None
            and selected.isdigit()
            and 0 <= int(selected) < len(q["options"])
        )

        is_correct = (
            valid_selection
            and int(selected) == q["answer"]
        )

        unit = q["unit"]

        # Count total questions for each unit
        if unit not in unit_stats:
            unit_stats[unit] = {
                "total": 0,
                "wrong": 0
            }

        unit_stats[unit]["total"] += 1

        if is_correct:
            correct_count += 1
        else:
            unit_stats[unit]["wrong"] += 1

        results.append({
            "question": q["question"],
            "options": q["options"],
            "correct_answer": q["answer"],
            "selected": int(selected) if valid_selection else None,
            "is_correct": is_correct,
            "explanation": q["explanation"]
        })

    total = len(questions)
    percentage = correct_count / total * 100 if total else 0

    # Calculate failure percentage for each unit
    unit_performance = []

    for unit, stats in unit_stats.items():
        failure_percentage = (
            stats["wrong"] / stats["total"] * 100
        )

        unit_performance.append({
            "unit": unit,
            "total": stats["total"],
            "wrong": stats["wrong"],
            "failure_percentage": round(failure_percentage, 2)
        })

    # Rank units from highest failure percentage to lowest
    unit_performance.sort(
        key=lambda x: x["failure_percentage"],
        reverse=True
    )

    # Keep only units where the student made mistakes
    wrong_units = [
        item["unit"]
        for item in unit_performance
        if item["wrong"] > 0
    ]

    # Save the student's quiz attempt in SQLite
    conn = sqlite3.connect("quiz_history.db")

    try:
        conn.execute("""
            INSERT INTO quiz_results (
                student_name,
                roll_number,
                course,
                score,
                total_questions,
                percentage
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            session["student_name"],
            session["roll_number"],
            course,
            correct_count,
            total,
            percentage
        ))

        conn.commit()

    finally:
        conn.close()

    session[f"quiz_{course}"] = {
        "percentage": percentage,
        "wrong_units": wrong_units,
        "unit_performance": unit_performance
    }


    # Save review answers in SQLite
    conn = sqlite3.connect("quiz_history.db")

    try:
        conn.execute("""
            INSERT INTO quiz_reviews (
                roll_number,
                course,
                results_json
            )
            VALUES (?, ?, ?)
        """, (
            session["roll_number"],
            course,
            json.dumps(results)
        ))

        conn.commit()

    finally:
        conn.close()

    return render_template(
        "quiz_result.html",
        course=course,
        score=correct_count,
        total=total,
        percentage=percentage,
        needs_practice=percentage < 40,
        passed=percentage >= 40
    )


def get_student_progress(roll_number):

    conn = sqlite3.connect("quiz_history.db")
    conn.row_factory = sqlite3.Row

    try:
        result = conn.execute("""
            SELECT
                AVG(percentage) AS average_score,
                MAX(percentage) AS highest_score,
                COUNT(*) AS total_attempts
            FROM quiz_results
            WHERE roll_number = ?
        """, (roll_number,)).fetchone()

        return {
            "average_score": round(result["average_score"] or 0, 2),
            "highest_score": round(result["highest_score"] or 0, 2),
            "total_attempts": result["total_attempts"]
        }

    finally:
        conn.close()

def get_quiz_history(roll_number):

    conn = sqlite3.connect("quiz_history.db")
    conn.row_factory = sqlite3.Row

    try:
        history = conn.execute("""
            SELECT
                course,
                score,
                total_questions,
                percentage,
                attempted_at
            FROM quiz_results
            WHERE roll_number = ?
            ORDER BY id DESC
        """, (roll_number,)).fetchall()

        return history

    finally:
        conn.close()

@app.route("/quiz/<course>/review")
def review_quiz(course):

    conn = sqlite3.connect("quiz_history.db")
    conn.row_factory = sqlite3.Row

    try:
        review = conn.execute("""
            SELECT results_json
            FROM quiz_reviews
            WHERE roll_number = ? AND course = ?
            ORDER BY id DESC
            LIMIT 1
        """, (
            session["roll_number"],
            course
        )).fetchone()

    finally:
        conn.close()

    if review is None:
        return redirect(url_for("show_quiz", course=course))

    results = json.loads(review["results_json"])

    return render_template(
        "quiz_review.html",
        course=course,
        results=results
    )

@app.route("/student-details", methods=["GET", "POST"])
def student_details():
    if request.method == "POST":
        student_name = request.form.get("student_name", "").strip()
        roll_number = request.form.get("roll_number", "").strip()

        if not student_name or not roll_number:
            return "Please enter both student name and roll number.", 400

        session["student_name"] = student_name
        session["roll_number"] = roll_number

        return redirect(url_for("home"))

    return render_template("student_details.html")


# Home Page
@app.route("/")

def home():
    if "student_name" not in session or "roll_number" not in session:
        return redirect(url_for("student_details"))

    progress = get_student_progress(session["roll_number"])

    return render_template(
        "index.html",
        progress=progress,
        student_name=session["student_name"]
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("student_details"))


@app.route("/student-progress")
def student_progress():
    if "student_name" not in session or "roll_number" not in session:
        return redirect(url_for("student_details"))

    progress = get_student_progress(session["roll_number"])

    records_per_page = 15
    page = request.args.get("page", 1, type=int)
    page = max(page, 1)

    conn = sqlite3.connect("quiz_history.db")
    conn.row_factory = sqlite3.Row

    try:
        total_records = conn.execute("""
            SELECT COUNT(*)
            FROM quiz_results
            WHERE roll_number = ?
        """, (session["roll_number"],)).fetchone()[0]

        total_pages = (total_records + records_per_page - 1) // records_per_page
        page = min(page, max(total_pages, 1))

        offset = (page - 1) * records_per_page

        quiz_history = conn.execute("""
            SELECT course, score, total_questions, percentage, attempted_at
            FROM quiz_results
            WHERE roll_number = ?
            ORDER BY id DESC
            LIMIT ? OFFSET ?
        """, (session["roll_number"], records_per_page, offset)).fetchall()

    finally:
        conn.close()

    return render_template(
        "student_progress.html",
        progress=progress,
        quiz_history=quiz_history,
        page=page,
        total_pages=total_pages,
        total_records=total_records,
        student_name=session["student_name"]
    )


# Courses Page
@app.route("/courses")
def courses():
    return render_template("courses.html")


# Contact Page
@app.route("/contact")
def contact():
    return render_template("contact.html")

@app.route("/computer_fundamentals")
def computer_fundamentals():
    return render_template("computer_fundamentals.html")


@app.route("/OSandFM")
def OSandFM():
    return render_template("OSandFM.html")


@app.route("/internet_browsing")
def internet_browsing():
    return render_template("internet_browsing.html")


@app.route("/file_management")
def file_management():
    return render_template("file_management.html")


@app.route("/typing_skills")
def typing_skills():
    return render_template("typing_skills.html")


@app.route("/msword")
def msword():
    return render_template("msword.html")


@app.route("/mspowerpoint")
def mspowerpoint():
    return render_template("mspowerpoint.html")


@app.route("/mssheets")
def mssheets():
    return render_template("mssheets.html")

@app.route("/websitecreation")
def websitecreation():
    return render_template("websitecreation.html")

@app.route("/intro_to_coding")
def intro_to_coding():
    return render_template("introtocoding.html")






# Display a course quiz
@app.route("/quiz/<course>")
def show_quiz(course):
    questions = QUIZZES.get(course)

    if questions is None:
        return "Course not found", 404

    # Never send the correct answers to the quiz page
    public_questions = [
        {
            "id": q["id"],
            "unit": q["unit"],
            "question": q["question"],
            "options": q["options"]
        }
        for q in questions
    ]

    return render_template(
        "quizzes/quiz.html",
        course=course,
        questions=public_questions
    )


# Display recommended practice

@app.route("/practice/<course>")
def show_practice(course):
    result = session.get(f"quiz_{course}")

    # Require a completed quiz first
    if result is None:
        return redirect(url_for("show_quiz", course=course))

    # Only students scoring below 40% need this practice page
    if result["percentage"] >= 40:
        return redirect(url_for("show_quiz", course=course))

    practice_data = PRACTICE.get(course, {})

    # Get topics in order of highest failure percentage
    unit_performance = result.get("unit_performance", [])

    recommended = {
        item["unit"]: practice_data.get(item["unit"], [])
        for item in unit_performance
        if item["wrong"] > 0 and practice_data.get(item["unit"])
    }

    return render_template(
        "practice/practice.html",
        course=course,
        practice_by_unit=recommended,
        unit_performance=unit_performance
    )

if __name__ == "__main__":
    app.run(debug=True, port=5001)