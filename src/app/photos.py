"""Brings a post's photos from Google Drive, and the admin page that sets each client's Drive folder.

One KriyoLabs Drive: a folder per client, and inside it a folder per topic (Post.drive_folder).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.businesses import CurrentBusiness
from app.content import changeable_post
from app.database import get_db
from app.drive import Drive, DriveError, DriveFile, folder_id, robot_email
from app.images import MAX_UPLOAD_MB, ImageError, file_order, path_of, store_photo
from app.models import Business, MediaAsset, Post
from app.templating import templates

router = APIRouter(prefix="/clients", include_in_schema=False, default_response_class=HTMLResponse)
Db = Annotated[Session, Depends(get_db)]

PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}
MAX_PHOTOS = 20  # from one folder


def same_name(name: str) -> str:
    """Capitals and extra spaces don't matter."""
    return " ".join(name.split()).casefold()


def find_folder(drive: Drive, business: str, parent: str, name: str) -> DriveFile:
    """The topic folder, looked for only inside this client's folder, so clients' photos never mix."""
    folders = [file for file in drive.children(parent) if file.is_folder]
    found = [folder for folder in folders if same_name(folder.name) == same_name(name)]
    if len(found) == 1:
        return found[0]
    if found:
        raise DriveError(f'{business} has {len(found)} Drive folders called "{name}". Rename one of them.')
    names = ", ".join(sorted(folder.name for folder in folders)[:20])
    raise DriveError(f'{business} has no Drive folder called "{name}". ' + (f"It has: {names}." if names else "It has no folders yet."))


def source_of(post: Post) -> tuple[int, str | None, str | None]:
    return post.business_id, post.business.drive_folder_id, post.drive_folder


def get_photos(db: Session, post_id: int) -> list[str]:
    """Copy the photos of the post's Drive folder, and return what was left out and why.

    Photos that didn't change aren't downloaded again. Slides already made keep their photos.
    """
    post = changeable_post(db, post_id)
    source = source_of(post)
    _, parent, name = source
    business = post.business.name
    if not parent:
        raise DriveError(f"{business} has no Drive folder yet. Set it on the Clients page.")
    if not name:
        raise DriveError('This post has no photo folder yet. Enter its name under "Edit details".')
    known = {photo.drive_file_id: (photo.md5, photo.file_url) for photo in post.photos}
    db.commit()  # don't keep the post locked during the download

    drive = Drive()
    files = [file for file in drive.children(find_folder(drive, business, parent, name).id) if not file.is_folder]
    photos = sorted((file for file in files if file.type in PHOTO_TYPES), key=lambda file: file_order(file.name))
    left_out = [f"{file.name}: not a photo we can use." for file in files if file.type not in PHOTO_TYPES]
    if len(photos) > MAX_PHOTOS:
        left_out.append(f"Only the first {MAX_PHOTOS} of {len(photos)} photos are used.")

    rows = []
    for file in photos[:MAX_PHOTOS]:
        md5, url = known.get(file.id, ("", ""))
        try:
            if not (file.md5 and file.md5 == md5 and path_of(url)):
                if file.size > MAX_UPLOAD_MB * 1024 * 1024:
                    raise ImageError(f"{file.name} is larger than {MAX_UPLOAD_MB} MB.")
                url = store_photo(file.name, drive.download(file))
        except ImageError as error:
            left_out.append(str(error))
            continue
        rows.append({"drive_file_id": file.id, "name": file.name[:300], "md5": file.md5, "file_url": url})
    if not rows:
        raise DriveError(" ".join([f'The Drive folder "{name}" has no photos we can use.', *left_out]))

    post = changeable_post(db, post_id)
    if source_of(post) != source:
        raise DriveError("The post was changed meanwhile. Get the photos again.")
    db.execute(delete(MediaAsset).where(MediaAsset.post_id == post_id))
    db.add_all(MediaAsset(post_id=post_id, position=n, **row) for n, row in enumerate(rows, start=1))
    db.commit()
    return left_out


def show(request: Request, business: Business, message: str = "", status_code: int = 200, link: str | None = None):
    name, folders = None, []
    if business.drive_folder_id:
        try:
            drive = Drive()
            name = drive.folder_name(business.drive_folder_id)
            folders = sorted(file.name for file in drive.children(business.drive_folder_id) if file.is_folder)
        except DriveError as error:
            message = message or str(error)
    if link is None:
        saved = business.drive_folder_id
        link = f"https://drive.google.com/drive/folders/{saved}" if saved else ""
    context = {
        "business": business,
        "name": name,
        "folders": folders,
        "email": robot_email(),
        "link": link,
        "message": message,
    }
    return templates.TemplateResponse(request, "client_folder.html", context, status_code=status_code)


@router.get("/{business_id}/folder")
def folder_page(request: Request, business: CurrentBusiness):
    return show(request, business)


@router.post("/{business_id}/folder")
def update_folder(request: Request, business: CurrentBusiness, db: Db, link: Annotated[str, Form()] = ""):
    link = link.strip()
    new = folder_id(link) if link else None
    try:
        if link and not new:
            raise DriveError("This isn't a Drive folder link. Open the folder in Drive and copy the address.")
        if new:
            other = db.scalar(select(Business).where(Business.drive_folder_id == new, Business.id != business.id))
            if other:
                raise DriveError(f"This is already the folder of {other.name}. Each client needs its own.")
            Drive().folder_name(new)  # checks that it opens
    except DriveError as error:
        return show(request, business, f"Nothing was saved. {error}", 422, link)
    if new != business.drive_folder_id:
        business.drive_folder_id = new
        # They came from the old folder, which may have been another client's. Slides already made stay
        posts = select(Post.id).where(Post.business_id == business.id)
        db.execute(delete(MediaAsset).where(MediaAsset.post_id.in_(posts)))
        db.commit()
    return RedirectResponse(f"/clients/{business.id}/folder", status_code=303)
