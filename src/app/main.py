from html import escape
from typing import Annotated

from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse

from app.publisher import PublishError, publish_facebook, publish_image
from app.webhook import router as webhook_router

app = FastAPI(title="Social Automation")
app.include_router(webhook_router)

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
    targets = [("Instagram", publish_image)] * bool(instagram) + [("Facebook", publish_facebook)] * bool(facebook)
    if not targets:
        notice = '<div class="msg bad">Choose Instagram, Facebook or both.</div>'
        return render(image_url, caption, hashtags, bool(instagram), bool(facebook), notice)

    text = full_caption(caption, hashtags)
    lines = []
    for name, send in targets:
        try:
            result = send(image_url, text)
            link = escape(result["permalink"])
            lines.append(
                f'<div class="msg good">{name}: published (ID {escape(result["media_id"])}). '
                f'<a href="{link}" target="_blank">View post</a></div>'
            )
        except PublishError as error:
            lines.append(f'<div class="msg bad">{name} failed: {escape(str(error))}</div>')
    return render(image_url, caption, hashtags, bool(instagram), bool(facebook), "".join(lines))
