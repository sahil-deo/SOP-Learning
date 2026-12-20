import os
import uuid

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile, WebSocket
from pydantic import BaseModel, StrictInt

from . import config, jobs, learning, live, workflows
from .auth import current_user, hash_password, make_token, public_user, require_admin, require_employee, verify_password
from .errors import Conflict, NotFound, Unauthorized, UserError
from .store import store

auth_router = APIRouter(prefix="/api/auth")
admin_router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
employee_router = APIRouter(prefix="/api/employee", dependencies=[Depends(require_employee)])
jobs_router = APIRouter(prefix="/api/jobs")


class LoginBody(BaseModel):
    org_id: str
    email: str
    password: str


class EmployeeBody(BaseModel):
    name: str
    email: str
    password: str


class AnswersBody(BaseModel):
    session_id: str
    answers: dict[str, StrictInt]


class SopUpdateBody(BaseModel):
    category: str | None = None
    title: str | None = None


class VisualBody(BaseModel):
    feedback: str = ""
    reset: bool = False


def find_user(email: str) -> dict | None:
    users = store.list("users", email=email.strip().lower())
    return users[0] if users else None


def get_sop(sop_id: str) -> dict:
    sop = store.get("sops", sop_id)
    if not sop:
        raise NotFound("That SOP no longer exists.")
    return sop


def get_employee(user_id: str) -> dict:
    user = store.get("users", user_id)
    if not user or user["role"] != "employee":
        raise NotFound("That employee no longer exists.")
    return user


def sop_busy_error() -> Conflict:
    return Conflict("A new version of this SOP is already being processed.",
                    hint="Wait for it to finish, then upload again.")


def default_title(filename: str) -> str:
    stem = os.path.splitext(os.path.basename(filename))[0]
    return " ".join(stem.replace("-", " ").replace("_", " ").split()).title() or "Untitled SOP"


async def read_uploads(files: list[UploadFile] | None) -> list[tuple[str, bytes]]:
    return [(f.filename, await f.read()) for f in (files or []) if f.filename]


# ---------- auth ----------

@auth_router.post("/login")
def login(body: LoginBody):
    user = find_user(body.email)
    if body.org_id.strip().lower() != config.ORG_ID or not user or not verify_password(body.password, user["password_hash"]):
        raise Unauthorized("That org id, email or password is incorrect.", hint="Check them and try again.")
    return {"token": make_token(user), "user": public_user(user)}


@auth_router.get("/me")
def me(user: dict = Depends(current_user)):
    return public_user(user)


# ---------- admin ----------

@admin_router.get("/sops")
def admin_list_sops():
    out = [{"id": s["id"], "title": s["title"], "category": s.get("category") or "General",
            "latest_version": s["latest_version"], "created_at": s["created_at"],
            "concept_count": len(learning.latest_version(s)["concepts"])} for s in store.list("sops")]
    return sorted(out, key=lambda s: s["created_at"])


@admin_router.post("/sops")
async def admin_create_sops(title: str = Form(""), category: str = Form("General"), text: str = Form(""),
                            files: list[UploadFile] | None = File(None), admin: dict = Depends(require_admin)):
    """One background job per file, so several SOPs can be processed at the same time."""
    uploads = await read_uploads(files)
    if len(uploads) > config.MAX_FILES_PER_UPLOAD:
        raise UserError(f"You can upload up to {config.MAX_FILES_PER_UPLOAD} files at a time.")
    if not uploads and not text.strip():
        raise UserError("There is nothing to upload.", hint="Choose one or more files, or paste the SOP text.")
    if not uploads and not title.strip():
        raise UserError("Give the SOP a title.", hint="A title is needed when you paste text instead of uploading a file.")

    cat = category.strip() or "General"
    started = []
    for filename, data in uploads or [(None, None)]:
        sop_title = title.strip() if (len(uploads) <= 1 and title.strip()) else default_title(filename or "")
        job_id = jobs.start(
            admin, sop_title, "publish",
            lambda progress, t=sop_title, f=filename, d=data, c=cat: workflows.publish_sop(
                admin, t, f, d, text, None, progress, category=c))
        started.append({"job_id": job_id, "label": sop_title, "filename": filename})
    return {"jobs": started}


@admin_router.patch("/sops/{sop_id}")
def admin_update_sop(sop_id: str, body: SopUpdateBody):
    sop = get_sop(sop_id)
    if body.category is not None:
        sop["category"] = body.category.strip() or "General"
    if body.title is not None and body.title.strip():
        sop["title"] = body.title.strip()
    store.put("sops", sop["id"], sop)
    return {"id": sop["id"], "title": sop["title"], "category": sop.get("category") or "General"}


@admin_router.get("/sops/{sop_id}")
def admin_get_sop(sop_id: str):
    sop = get_sop(sop_id)
    version = learning.latest_version(sop)
    concepts = [
        {**c, "has_visual": bool(store.get("visuals", workflows._lesson_id(sop["id"], c)))}
        for c in version["concepts"]
    ]
    return {"id": sop["id"], "title": sop["title"], "category": sop.get("category") or "General",
            "latest_version": sop["latest_version"], "concepts": concepts, "removed": version["removed"]}


@admin_router.get("/sops/{sop_id}/concepts/{concept_key}/visual")
def admin_get_visual(sop_id: str, concept_key: str):
    vis = workflows.get_lesson_visual(get_sop(sop_id), concept_key)
    return {"visual": vis}


@admin_router.post("/sops/{sop_id}/concepts/{concept_key}/visual")
def admin_generate_visual(sop_id: str, concept_key: str, body: VisualBody):
    vis = workflows.generate_lesson_visual(
        get_sop(sop_id), concept_key, feedback=body.feedback, reset=body.reset
    )
    return {"visual": vis}


@admin_router.delete("/sops/{sop_id}/concepts/{concept_key}/visual")
def admin_delete_visual(sop_id: str, concept_key: str):
    workflows.delete_lesson_visual(get_sop(sop_id), concept_key)
    return {"ok": True}


@admin_router.post("/sops/{sop_id}/versions")
async def admin_add_version(sop_id: str, text: str = Form(""), files: list[UploadFile] | None = File(None),
                            admin: dict = Depends(require_admin)):
    sop = get_sop(sop_id)
    uploads = await read_uploads(files)
    if len(uploads) > 1:
        raise UserError("Upload one file for a new version.")
    if not uploads and not text.strip():
        raise UserError("There is nothing to upload.", hint="Choose a file, or paste the updated SOP text.")
    lock_key = f"sop:{sop_id}"
    filename, data = uploads[0] if uploads else (None, None)

    def run_version(progress):
        fresh_sop = get_sop(sop_id)
        return workflows.publish_sop(admin, fresh_sop["title"], filename, data, text, fresh_sop, progress)

    job_id = jobs.start(
        admin, f"{sop['title']} (new version)", "publish", run_version,
        lock_key=lock_key, conflict_error=sop_busy_error())
    return {"jobs": [{"job_id": job_id, "label": f"{sop['title']} (new version)", "filename": filename}]}


@admin_router.delete("/sops/{sop_id}")
def admin_delete_sop(sop_id: str):
    sop = get_sop(sop_id)
    if jobs.active_job(f"sop:{sop_id}"):
        raise Conflict("This SOP is being updated right now.", hint="Wait for the upload to finish, then delete it.")
    learning.delete_sop(sop)
    return {"ok": True}


@admin_router.get("/employees")
def admin_list_employees():
    sops = sorted(store.list("sops"), key=lambda s: s["created_at"])
    out = [{**public_user(u), "progress": [learning.sop_progress(u["id"], s) for s in sops]}
           for u in store.list("users", role="employee")]
    return sorted(out, key=lambda u: u["name"].lower())


@admin_router.post("/employees")
def admin_create_employee(body: EmployeeBody):
    email = body.email.strip().lower()
    if not body.name.strip() or not email:
        raise UserError("Enter the employee's name and email.")
    if len(body.password) < 6:
        raise UserError("That password is too short.", hint="Use at least 6 characters.")
    if find_user(email):
        raise Conflict("An account with that email already exists.", hint="Use a different email address.")
    store.put("users", uuid.uuid4().hex[:10], {
        "email": email, "name": body.name.strip(), "role": "employee",
        "password_hash": hash_password(body.password), "created_at": learning.now()})
    return {"ok": True}


@admin_router.get("/employees/{user_id}")
def admin_employee_profile(user_id: str):
    user = get_employee(user_id)
    return {"user": public_user(user), **learning.employee_profile(user)}


@admin_router.delete("/employees/{user_id}")
def admin_delete_employee(user_id: str):
    learning.delete_user(get_employee(user_id))
    return {"ok": True}


# ---------- employee ----------

@employee_router.get("/sops")
def employee_sops(user: dict = Depends(require_employee)):
    sops = sorted(store.list("sops"), key=lambda s: s["created_at"])
    return [learning.sop_progress(user["id"], s) for s in sops]


@employee_router.get("/sops/{sop_id}/assessment")
def employee_assessment(sop_id: str, kind: str = "assess", user: dict = Depends(require_employee)):
    if kind not in ("assess", "pre"):
        raise UserError("Invalid assessment type.")
    return learning.start_assessment(user["id"], get_sop(sop_id), kind=kind)


@employee_router.post("/sops/{sop_id}/assessment")
def employee_submit(sop_id: str, body: AnswersBody, user: dict = Depends(require_employee)):
    return learning.submit_assessment(user["id"], get_sop(sop_id), body.session_id, body.answers)


@employee_router.post("/sops/{sop_id}/course")
async def employee_course(sop_id: str, user: dict = Depends(require_employee)):
    sop = get_sop(sop_id)
    cached = workflows.cached_course(user, sop)
    if cached is not None:
        return {"course": cached}

    def run_course(progress):
        fresh_sop = get_sop(sop_id)
        return workflows.build_course(user, fresh_sop, progress)

    job_id = jobs.start(user, f"Course: {sop['title']}", "course", run_course,
                        lock_key=f"course:{user['id']}:{sop_id}", reuse=True)
    return {"job_id": job_id}


@employee_router.get("/sops/{sop_id}/lessons/{concept_key}/audio")
def employee_lesson_audio(sop_id: str, concept_key: str, user: dict = Depends(require_employee)):
    wav = workflows.get_lesson_audio(get_sop(sop_id), concept_key)
    return Response(content=wav, media_type="audio/wav", headers={"Cache-Control": "private, max-age=3600"})


@employee_router.post("/sops/{sop_id}/lessons/{concept_key}/visual")
def employee_lesson_visual(sop_id: str, concept_key: str, user: dict = Depends(require_employee)):
    sop = get_sop(sop_id)
    vis = workflows.get_lesson_visual(sop, concept_key) or workflows.generate_lesson_visual(sop, concept_key)
    return {"visual": vis}


@auth_router.websocket("/live/{sop_id}/{concept_key}")
async def live_tutor_ws(websocket: WebSocket, sop_id: str, concept_key: str, token: str | None = None):
    await live.run_live_tutor(websocket, sop_id, concept_key, token)


# ---------- jobs ----------

def own_job(job_id: str, user: dict) -> dict:
    job = store.get("jobs", job_id)
    if not job or job["user_id"] != user["id"]:
        raise NotFound("That job no longer exists.")
    return job


@jobs_router.get("")
def list_jobs(kind: str | None = None, user: dict = Depends(current_user)):
    return jobs.list_for(user["id"], kind)


@jobs_router.get("/{job_id}")
def get_job(job_id: str, user: dict = Depends(current_user)):
    return jobs.view(own_job(job_id, user))


@jobs_router.delete("/{job_id}")
def dismiss_job(job_id: str, user: dict = Depends(current_user)):
    job = own_job(job_id, user)
    if job["status"] in ("queued", "running"):
        raise Conflict("That job is still running.")
    store.delete("jobs", job_id)
    return {"ok": True}
