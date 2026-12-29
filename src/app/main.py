import secrets
from html import escape
from typing import Annotated

from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse
from starlette.middleware.sessions import SessionMiddleware

from app.accounts import router as accounts_router
from app.approvals import router as approvals_router
from app.auth import require_login
from app.auth import router as auth_router
from app.businesses import router as businesses_router
from app.config import settings
from app.dashboard import router as dashboard_router
from app.images import router as images_router
from app.lessons import router as lessons_router
from app.logins import router as logins_router
from app.looks import router as looks_router
from app.photos import router as photos_router
from app.posts import router as posts_router
from app.publisher import PublishError, publish_facebook, publish_instagram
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

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>KriyoLabs Social Automation</title>
<style>
 body{{font-family:system-ui,sans-serif;max-width:560px;margin:40px auto;padding:0 16px;color:#222}}
 .card{{border:1px solid #ddd;border-radius:12px;padding:20px}}
 img{{width:100%;border-radius:8px}}
 textarea,input[type=text]{{width:100%;box-sizing:border-box;padding:8px;margin:6px 0 14px;font:inherit}}
 button{{padding:12px 20px;border:0;border-radius:8px;font:inherit;cursor:pointer}}
 .ok{{background:#16a34a;color:#fff}} .msg{{padding:12px;border-radius:8px;margin-bottom:16px}}
 .good{{background:#dcfce7}} .bad{{background:#fee2e2}}
 .where label{{display:inline-block;margin-right:18px}}
</style></head><body>
<form method="post" action="/logout" style="float:right"><a href="/posts">Posts</a> <a href="/docs">API docs</a> <button>Log out</button></form>
<h1>KriyoLabs Social Automation</h1>
<p>Review the post below. It is published to the connected Instagram Business account and
Facebook Page only after you press <b>Approve and publish</b>.</p>
{message}
<div class="card">
 <form method="post" action="/publish">
  <label>Image link (public JPEG)</label>
  <input type="text" name="image_url" value="{image_url}" required>
  {preview}
  <label>Caption</label>
  <textarea name="caption" rows="4" required>{caption}</textarea>
  <label>Hashtags</label>
  <input type="text" name="hashtags" value="{hashtags}" placeholder="#kriyolabs #automation">
  <div class="where"><b>Publish to:</b><br>
   <label><input type="checkbox" name="instagram" value="1" {ig_checked}> Instagram</label>
   <label><input type="checkbox" name="facebook" value="1" {fb_checked}> Facebook</label>
  </div><br>
  <button class="ok" type="submit">Approve and publish</button>
 </form>
</div></body></html>"""


def render(image_url="", caption="", hashtags="", instagram=True, facebook=True, message="") -> str:
    preview = f'<img src="{escape(image_url)}" alt="Post preview">' if image_url else ""
    return PAGE.format(
        image_url=escape(image_url), caption=escape(caption), hashtags=escape(hashtags), message=message,
        preview=preview, ig_checked="checked" if instagram else "", fb_checked="checked" if facebook else "",
    )


def full_caption(caption: str, hashtags: str) -> str:
    tags = " ".join(t if t.startswith("#") else f"#{t}" for t in hashtags.split())
    return f"{caption.strip()}\n\n{tags}" if tags else caption.strip()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def home():
    return render(
        image_url="https://picsum.photos/id/1015/1080/1080.jpg",
        caption="Draft caption waiting for approval.",
        hashtags="#kriyolabs #automation",
    )


@app.post("/publish", response_class=HTMLResponse)
def publish(
    image_url: Annotated[str, Form()],
    caption: Annotated[str, Form()],
    hashtags: Annotated[str, Form()] = "",
    instagram: Annotated[str, Form()] = "",
    facebook: Annotated[str, Form()] = "",
):
    targets = [("Instagram", publish_instagram, settings.ig_user_id)] * bool(instagram)
    targets += [("Facebook", publish_facebook, settings.fb_page_id)] * bool(facebook)
    if not targets:
        notice = '<div class="msg bad">Choose Instagram, Facebook or both.</div>'
        return render(image_url, caption, hashtags, bool(instagram), bool(facebook), notice)

    text = full_caption(caption, hashtags)
    lines = []
    for name, send, account_id in targets:
        try:
            result = send(account_id, [image_url], text)
            link = escape(result.link or "")
            lines.append(
                f'<div class="msg good">{name}: published (ID {escape(result.post_id)}). '
                f'<a href="{link}" target="_blank">View post</a></div>'
            )
        except PublishError as error:
            lines.append(f'<div class="msg bad">{name} failed: {escape(str(error))}</div>')
    return render(image_url, caption, hashtags, bool(instagram), bool(facebook), "".join(lines))
