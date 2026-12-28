import pytest

from app.checker import PostText, Rules, Slide, check, full_caption, join_hashtags

RULES = Rules(
    banned=["pain-free", "cure", "100%"],
    closing_line="Book your visit today.",
    brand_hashtags=["#DentalCare", "#HealthySmile"],
    sources='{"phone": "91 98765 43210", "offer": "Check-up ₹1,500"}',
)


def post_text(**changes) -> PostText:
    caption = "word " * 60 + "Book your visit today. 😊"
    return PostText(
        **{
            "slides": [Slide(headline="Brush well", body="Two minutes, twice a day.")] * 5,
            "instagram_caption": caption,
            "facebook_caption": caption,
            "hashtags": ["#Brushing", "#Teeth", "#Smile"],
        }
        | changes
    )


def with_slide(headline="Good headline", body="Good body.") -> PostText:
    return post_text(slides=[Slide(headline="Brush", body="Well.")] * 4 + [Slide(headline=headline, body=body)])


def with_caption(text: str) -> PostText:
    return post_text(instagram_caption="word " * 60 + text + " Book your visit today.")


def test_good_text_passes():
    assert check(post_text(), RULES) == []


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (post_text(slides=[Slide(headline="One", body="Two")]), "exactly 5"),
        (with_slide(headline="one two three four five six seven eight nine"), "Slide 5 headline has 9 words"),
        (with_slide(body="word " * 26), "Slide 5 body has 26 words"),
        (with_slide(headline="  "), "Slide 5 headline is empty"),
        (with_slide(headline="Smile 😊"), "emoji"),
        (post_text(instagram_caption="Too short. Book your visit today."), "Instagram caption has 6 words"),
        (post_text(facebook_caption="word " * 60), "closing line"),
        (with_caption("#Smile"), "hashtag inside"),
        (post_text(hashtags=["#Two Words", "#A", "#B"]), "one word"),
        (post_text(hashtags=["#dentalcare", "#A"]), "Add 2 more"),
        (with_slide(body="It is Pain Free!"), "banned phrase 'pain-free'"),
        (with_slide(body="It is pain–free!"), "banned phrase 'pain-free'"),
        (with_slide(body="100% safe"), "banned phrase '100%'"),
        (post_text(hashtags=["#PainFreeDentist", "#A", "#B"]), "banned phrase 'pain-free'"),
        (post_text(hashtags=["#painfreedentist", "#A", "#B"]), "banned phrase 'pain-free'"),
        (with_caption("Only ₹999."), "'₹999' is not in the given facts"),
        (with_caption("Only Rs. 2,000 now."), "is not in the given facts"),
        (with_caption("Now 20% off."), "'20%' is not in the given facts"),
        (with_caption("Call 91234 56789."), "'91234 56789' is not in the given facts"),
        (with_caption("See www.example.com"), "is not in the given facts"),
        (with_caption("आज ही आइए"), "not in English"),
    ],
)
def test_each_problem_is_found(bad, message):
    assert message in "\n".join(check(bad, RULES))


def test_given_facts_and_innocent_words_are_allowed():
    text = "Call 91 98765 43210. Check-up ₹1500. Brush for 2 minutes, 9:00 AM. A manicure is secure."
    assert check(with_caption(text), RULES) == []


def test_other_languages_are_allowed_when_chosen():
    assert check(with_caption("आज ही आइए"), Rules(language="Hindi", brand_hashtags=["#A", "#B"])) == []


def test_hashtags_start_with_the_brands_own():
    assert join_hashtags(["DentalCare", "#Smile"], ["#smile", "#A", "#B", "#C", "#D"]) == [
        "#DentalCare", "#Smile", "#A", "#B", "#C",
    ]  # fmt: skip
    assert full_caption("Hello ", post_text(), RULES).startswith("Hello\n\n#DentalCare #HealthySmile #Brushing")
