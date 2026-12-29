import secrets
from typing import Annotated

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.accounts import router as accounts_router
from app.approvals import router as approvals_router
from app.auth import require_login
from app.auth import router as auth_router
from app.businesses import router as businesses_router
from app.clients import router as clients_router
from app.config import settings
from app.dashboard import router as dashboard_router
from app.home import router as home_router
from app.images import router as images_router
from app.lessons import router as lessons_router
from app.logins import router as logins_router
from app.looks import router as looks_router
from app.photos import router as photos_router
from app.posts import router as posts_router
from app.publisher import PublishError, publish_facebook, publish_instagram
from app.templating import STATIC, templates
from app.webhook import router as webhook_router

app = FastAPI(title="Social Automation")
app.middleware("http")(require_login)
# Added last so it runs first: require_login needs the session it loads
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret or secrets.token_urlsafe(32),
    max_age=14 * 24 * 60 * 60,  # stay logged in for 14 days
    same_site="lax",  # other websites can't submit forms as you
    https_only=settings.cookie_secure,
)
app.include_router(auth_router)
app.include_router(webhook_router)
app.include_router(businesses_router)
app.include_router(approvals_router)
app.include_router(posts_router)
app.include_router(images_router)
app.include_router(looks_router)
app.include_router(photos_router)
app.include_router(lessons_router)
app.include_router(accounts_router)
app.include_router(logins_router)
app.include_router(dashboard_router)
app.include_router(clients_router)
app.include_router(home_router)

app.mount("/static", StaticFiles(directory=STATIC))


def render(request: Request, image_url="", caption="", hashtags="", instagram=True, facebook=True, results=()):
    context = {
        "image_url": image_url, "caption": caption, "hashtags": hashtags,
        "instagram": instagram, "facebook": facebook, "results": results,
    }  # fmt: skip
    return templates.TemplateResponse(request, "publish.html", context)


def full_caption(caption: str, hashtags: str) -> str:
    tags = " ".join(t if t.startswith("#") else f"#{t}" for t in hashtags.split())
    return f"{caption.strip()}\n\n{tags}" if tags else caption.strip()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/publish", response_class=HTMLResponse)
def publish_page(request: Request):
    return render(
        request,
        image_url="https://picsum.photos/id/1015/1080/1080.jpg",
        caption="Draft caption waiting for approval.",
        hashtags="#kriyolabs #automation",
    )


@app.post("/publish", response_class=HTMLResponse)
def publish(
    request: Request,
    image_url: Annotated[str, Form()],
    caption: Annotated[str, Form()],
    hashtags: Annotated[str, Form()] = "",
    instagram: Annotated[str, Form()] = "",
    facebook: Annotated[str, Form()] = "",
):
    targets = [("Instagram", publish_instagram, settings.ig_user_id)] * bool(instagram)
    targets += [("Facebook", publish_facebook, settings.fb_page_id)] * bool(facebook)
    if not targets:
        notice = [(False, "Choose Instagram, Facebook or both.", None)]
        return render(request, image_url, caption, hashtags, bool(instagram), bool(facebook), notice)

    text = full_caption(caption, hashtags)
    results = []
    for name, send, account_id in targets:
        try:
            result = send(account_id, [image_url], text)
            results.append((True, f"{name}: published (ID {result.post_id}).", result.link))
        except PublishError as error:
            results.append((False, f"{name} failed: {error}", None))
    return render(request, image_url, caption, hashtags, bool(instagram), bool(facebook), results)
