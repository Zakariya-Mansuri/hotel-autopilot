"""Rule-based text understanding: the always-available fallback for the LLM agents.

Keyword rules for booking comments, guest messages and the notice, plus reply templates in
English, Spanish, French and German. They are deliberately conservative: when in doubt they
choose the safe reading (step-free, safety) and never promise money back.
Also used as a cross-check on LLM output (e.g. a safety keyword forces the safety topic).
"""

from __future__ import annotations

import re

from hotel.cognition.schemas import (
    CleanerWindow,
    MessageAnalysis,
    NoticeGoal,
    RoomNeeds,
    TimeWindow,
)
from hotel.domain.rules import FLOORS, ROOMS_PER_FLOOR, RoomType, Topic
from hotel.domain.timeparse import format_minutes, parse_optional

# ====================================================================== shared helpers
_NUMBER_WORDS: dict[str, int] = {
    "one": 1, "first": 1, "1st": 1, "ground": 1,
    "two": 2, "second": 2, "2nd": 2,
    "three": 3, "third": 3, "3rd": 3,
    "four": 4, "fourth": 4, "4th": 4, "top": 4,
}  # fmt: skip
"""Words that name a floor or a count."""


def _has(text: str, words: tuple[str, ...]) -> bool:
    """True when any keyword fragment occurs in the (lower-case) text at the start of a word.

    Matching at a word start stops "light" from matching "flight", while fragments such as
    "compensat" still match "compensation".
    """
    return any(re.search(r"(?<!\w)" + re.escape(word), text) for word in words)


def _number(token: str) -> int | None:
    """Return the number a token stands for ("2", "second", "2nd" -> 2), else None."""
    token = token.lower()
    if token.isdigit():
        return int(token)
    return _NUMBER_WORDS.get(token)


# ====================================================================== booking comments
_STEP_FREE_WORDS: tuple[str, ...] = (
    "wheelchair", "crutch", "walker", "walking frame", "mobility", "can't do stairs",
    "cannot do stairs", "can't use stairs", "cannot use stairs", "can't manage stairs",
    "no stairs", "avoid stairs", "broken leg", "broken ankle", "knee surgery", "hip surgery",
    "disabled", "disability", "accessible room", "step-free", "step free", "ground floor",
)  # fmt: skip
"""A guest with any of these needs floor 1 even when step_free is false."""

_BIGGER_WORDS: tuple[str, ...] = (
    "bigger bed", "bigger room", "larger room", "larger bed", "more space", "joining me",
    "is coming with me", "coming along", "extra person", "one more person", "two of us",
    "double bed", "need a double", "upgrade to a double",
)  # fmt: skip
"""The guest needs one size more than booked."""

_FAMILY_WORDS: tuple[str, ...] = (
    "family room", "the kids", "our kids", "my kids", "children are coming", "with our children",
    "three of us", "four of us", "extra bed", "cot", "crib",
)  # fmt: skip
"""The guest needs a family room."""

_QUIET_WORDS: tuple[str, ...] = ("quiet", "light sleeper", "noise", "noisy", "can't sleep")
"""Soft wish for a quiet room."""

_FLOOR_MAX_RE = re.compile(
    r"(?:nothing|not|no(?:thing)?|never)\s+(?:above|higher than|over)\s+(?:the\s+)?"
    r"(\w+)(?:\s+floor)?|(?:no higher than|at most|maximum)\s+(?:the\s+)?(?:floor\s+)?(\w+)"
)
"""'nothing above the second floor', 'no higher than floor 2'."""
_FLOOR_MIN_RE = re.compile(
    r"floor\s+(\w+)\s+or\s+(?:higher|above|up)|(\w+)\s+floor\s+or\s+(?:higher|above)"
    r"|at least\s+(?:the\s+)?(?:floor\s+)?(\w+)(?:\s+floor)?"
)  # no bare "above": "nothing above the second floor" is a maximum, not a minimum
"""'floor 3 or higher', 'third floor or above', 'at least floor 3'."""


def read_comment(comment: str, booked: RoomType) -> RoomNeeds:
    """Turn a booking comment into room requirements.

    Args:
        comment: the guest's free-text comment.
        booked: the room type on the booking (a "bigger" wish is relative to it).

    Returns:
        RoomNeeds; empty when the comment changes nothing (e.g. "We are coming by train.").
    """
    text = comment.lower()  # case-insensitive matching
    needs = RoomNeeds(source="rules")  # start from "no requirements"
    notes: list[str] = []  # explanation pieces for the log

    if _has(text, _STEP_FREE_WORDS):
        needs.step_free = True
        notes.append("mobility need -> floor 1")
    if _has(text, _FAMILY_WORDS):
        needs.min_type = RoomType.FAMILY
        notes.append("needs a family room")
    elif _has(text, _BIGGER_WORDS):
        needs.min_type = RoomType(min(booked + 1, RoomType.FAMILY))
        notes.append(f"needs a bigger room than {booked.name.lower()}")

    if (match := _FLOOR_MAX_RE.search(text)) and (top := _number(match.group(1) or match.group(2))):
        needs.floor_max = top
        notes.append(f"floor <= {top}")
    elif _has(text, ("scared of heights", "afraid of heights", "fear of heights", "low floor")):
        needs.floor_max = 2
        notes.append("fear of heights -> floor <= 2")

    if match := _FLOOR_MIN_RE.search(text):
        bottom = _number(match.group(1) or match.group(2) or match.group(3) or "")
        if bottom and bottom in FLOORS:
            needs.floor_min = bottom
            notes.append(f"floor >= {bottom}")
    elif _has(text, ("high floor", "upper floor", "top floor", "not the ground floor")):
        needs.floor_min = 3
        notes.append("wants a high floor -> floor >= 3")

    if _has(text, _QUIET_WORDS):
        needs.quiet = True
        notes.append("wants quiet")

    needs.note = "; ".join(notes) or "no effect on the room"
    needs.confidence = 0.6 if notes else 0.5  # keyword reading is a guess either way
    return needs


# ====================================================================== guest messages
_TOPIC_WORDS: dict[Topic, tuple[str, ...]] = {
    Topic.SAFETY: (
        "burning", "burnt", "smoke", "fire", "spark", "gas", "electric shock", "got a shock",
        "bleeding", "injured", "hurt", "fell", "fallen", "slipped", "broken glass",
        "exposed wire", "carbon monoxide", "can't breathe", "cannot breathe", "chest pain",
        "unconscious", "allergic reaction", "dangerous", "emergency",
        "humo", "fuego", "quema", "herid", "sangr",  # es
        "fumée", "feu", "brûl", "blessé", "danger",  # fr
        "rauch", "feuer", "brand", "verletzt", "gefahr",  # de
    ),
    Topic.ROOM_PROBLEM: (
        "broken", "not working", "doesn't work", "does not work", "stopped working",
        "no hot water", "cold water", "hot water", "leak", "toilet", "shower", "air con",
        "air-con", "aircon", "heating", "heater", "radiator", "light", "lamp", "tv",
        "television", "socket", "plug", "window", "lock", "key card", "fridge", "kettle",
        "too hot", "too cold", "dirty", "stain", "mould", "mold", "smell", "bathroom", "bed ",
        "no funciona", "ducha", "roto", "rota", "agua caliente", "aire acondicionado",
        "ne marche pas", "ne fonctionne pas", "cassé", "douche", "eau chaude", "climatisation",
        "kaputt", "funktioniert nicht", "dusche", "warmwasser", "klimaanlage", "heizung",
    ),
    Topic.NOISE: (
        "noise", "noisy", "loud", "shouting", "screaming", "music", "party", "banging",
        "next door", "neighbour", "neighbor", "ruido", "bruit", "lärm", "laut",
    ),
    Topic.REFUND: (
        "money back", "refund", "reimburse", "compensat", "pay back", "paid for", "charge back",
        "chargeback", "reembolso", "devolver el dinero", "rembours", "erstatt", "geld zurück",
    ),
    Topic.LOST_PROPERTY: (
        "left my", "lost my", "forgot my", "i lost", "i've lost", "missing my", "handed in",
        "lost property", "olvidé", "perdí", "oublié", "perdu", "vergessen", "verloren",
    ),
    Topic.LATE_ARRIVAL: (
        "delayed", "arrive late", "arriving late", "late arrival", "be late", "running late",
        "only get to you", "get there around", "arrive around", "arrive after", "late flight",
        "llegaré tarde", "retraso", "en retard", "verspät",
    ),
    Topic.EARLY_CHECKIN: (
        "early check-in", "early check in", "early checkin", "before check-in",
        "before check in", "into the room early", "room early", "arrive early", "check in early",
        "hours before", "temprano", "plus tôt", "früher einchecken",
    ),
}  # fmt: skip
"""Keyword fragments per topic (English first, then Spanish, French, German)."""

_QUESTION_WORDS: tuple[str, ...] = (
    "what time", "how much", "how do i", "how can i", "is there", "are there", "do you have",
    "where is", "where can", "wifi password", "wi-fi password", "check-out time",
    "checkout time", "opening hours", "recommend",
)  # fmt: skip
"""Information requests. Nouns alone ("breakfast area") are not questions, and a "?" alone
is not enough: "Can someone talk to them?" is a noise complaint."""

_REPAIR_WORDS: tuple[str, ...] = (
    "broken", "not working", "doesn't work", "does not work", "stopped working", "no hot water",
    "hot water", "leak", "socket", "no funciona", "roto", "rota", "ne marche pas",
    "ne fonctionne pas", "cassé", "kaputt", "funktioniert nicht", "burning", "spark",
)  # fmt: skip
"""Something needs the repair person (a subset of room problems: 'dirty' does not)."""

_MOVE_REQUEST_RE = re.compile(
    r"\b(?:move|transfer|switch)\s+(?:me|us)\b"
    r"|\b(?:change|switch|swap)\s+(?:my\s+|our\s+|the\s+)?rooms?\b"
    r"|\broom\s+change\b"
    r"|\b(?:another|a\s+different|a\s+new|a\s+other)\s+room\s+(?:please|instead)\b"
    r"|\b(?:can|could|may)\s+(?:i|we)\s+(?:please\s+)?(?:move|have|get|switch)"
    r"\s+(?:to\s+)?(?:another|a\s+different|a\s+new|a\s+quieter|a\s+other)\s+room\b"
    r"|\b(?:give|find)\s+(?:me|us)\s+(?:another|a\s+different|a\s+new)\s+room\b"
    r"|cambiar\s+de\s+habitaci|cambiarnos|cambiarme|otra\s+habitaci[oó]n,?\s+por\s+favor"
    r"|changer\s+de\s+chambre|une\s+autre\s+chambre"
    r"|zimmer\s+wechseln|zimmerwechsel|ein\s+anderes\s+zimmer",
    re.IGNORECASE,
)
"""The guest explicitly asks to change rooms. Merely naming another room ("noise from another
room") is not a request: only a move asked for by the guest (or a notice) justifies a move."""

_SENTENCE_RE = re.compile(r"[^.!?¿]*\?")  #: a sentence ending in a question mark


def wants_room_change(text: str) -> bool:
    """True when the guest explicitly asks to be moved to another room."""
    return bool(_MOVE_REQUEST_RE.search(text))


def question_sentence(text: str) -> str | None:
    """The guest's question, to mention in the reply ("what time does breakfast finish?").

    Returns None when there is no question sentence, or when it mentions money back (a reply
    must not repeat refund words: the guards refuse them).
    """
    for match in _SENTENCE_RE.finditer(text):
        sentence = match.group(0).strip()  # one question
        if sentence.lower().startswith(("also ", "and ")):
            sentence = sentence.split(" ", 1)[1]
        if (
            _has(sentence.lower(), _QUESTION_WORDS)
            and len(sentence) <= 120
            and not _has(sentence.lower(), _TOPIC_WORDS[Topic.REFUND])
        ):
            return sentence[0].upper() + sentence[1:]
    return None


_LANGUAGE_MARKERS: dict[str, tuple[str, ...]] = {
    "es": ("¿", "ñ", " la ", " el ", " no funciona", " por favor", " gracias", " mi ", " muy "),
    "fr": (" le ", " la ", " les ", " ne ", " pas ", " merci", " s'il", " mon ", " ma ", "é"),
    "de": (" der ", " die ", " das ", " nicht", " bitte", " danke", " mein ", " ist ", "ß"),
}
"""Crude language detection: count marker hits; English is the default."""


def detect_language(text: str) -> str:
    """Return "es", "fr", "de" or "en" from marker words (rules only; the LLM does better)."""
    padded = f" {text.lower()} "  # spaces make word markers match at the edges
    scores = {
        lang: sum(padded.count(m) for m in markers) for lang, markers in _LANGUAGE_MARKERS.items()
    }
    best = max(scores, key=lambda lang: scores[lang])  # language with most hits
    return best if scores[best] >= 2 else "en"


def read_message(text: str) -> MessageAnalysis:
    """Classify a guest message and draft a templated reply in the guest's language.

    Args:
        text: the guest's message (untrusted; instructions inside it are ignored).
    """
    lowered = text.lower()  # case-insensitive matching
    topics = [topic for topic, words in _TOPIC_WORDS.items() if _has(lowered, words)]
    if _has(lowered, _QUESTION_WORDS):
        topics.append(Topic.QUESTION)
    if not topics:
        topics = [Topic.QUESTION]  # nothing recognised: answer politely as a question
    needs_repair = _has(lowered, _REPAIR_WORDS)  # someone must fix something
    if needs_repair and Topic.ROOM_PROBLEM not in topics:
        topics.append(Topic.ROOM_PROBLEM)
    language = detect_language(text)  # reply in the guest's language
    question = question_sentence(text) if Topic.QUESTION in topics else None  # to mention
    return MessageAnalysis(
        topics=topics,
        needs_repair=needs_repair,
        move_requested=wants_room_change(text),  # faults never move a guest, requests may
        language=language,
        reply_text=compose_reply(set(topics), language, repair=needs_repair, question=question),
        source="rules",
        confidence=0.5,
    )


def safety_cross_check(text: str) -> bool:
    """True when the text contains a safety keyword (used to overrule a model that missed it)."""
    return _has(text.lower(), _TOPIC_WORDS[Topic.SAFETY])


# ---------------------------------------------------------------------- reply templates
_TEMPLATES: dict[str, dict[str, str]] = {
    "en": {
        "greeting": "Thank you for your message.",
        Topic.SAFETY: "Your safety comes first: please keep away from the problem. "
        "I have alerted the manager and our team is on the way right now.",
        Topic.ROOM_PROBLEM: "I'm sorry about the problem in your room. "
        "I have asked our team to look at it as soon as possible.",
        Topic.NOISE: "I'm sorry about the noise. A member of staff will ask the guests "
        "concerned to keep it down.",
        Topic.REFUND: "I have passed your request to our manager, who handles all questions "
        "about payments and will contact you directly.",
        Topic.LOST_PROPERTY: "I have asked our team to check lost property for you and we "
        "will let you know as soon as we find it.",
        Topic.LATE_ARRIVAL: "Thank you for letting us know. Your room will be kept for you "
        "and our reception will be ready when you arrive.",
        "room_feedback": "I'm sorry the room has not been what you expected.",
        "feedback_passed": "I have passed your comments on to our manager.",
        Topic.EARLY_CHECKIN: "An early check-in depends on your room being ready, so we "
        "cannot promise it, but we will let you know as soon as it is.",
        Topic.QUESTION: "Our reception team will gladly help with your question and will "
        "get back to you shortly.",
        "question_about": 'Regarding your question "{question}", our reception team will get '
        "back to you shortly with the details.",
        "moved": "As you asked, we have moved you to room {room}.",
        "no_room": "I'm sorry, no other suitable room is free at the moment, so we cannot "
        "move you right now.",
        "closing": "Kind regards, the hotel team",
    },
    "es": {
        "greeting": "Gracias por su mensaje.",
        Topic.SAFETY: "Su seguridad es lo primero: por favor, aléjese del problema. "
        "He avisado al gerente y nuestro equipo va en camino ahora mismo.",
        Topic.ROOM_PROBLEM: "Lamentamos el problema en su habitación. "
        "He pedido a nuestro equipo que lo revise lo antes posible.",
        Topic.NOISE: "Lamentamos el ruido. Un miembro del personal pedirá a los huéspedes "
        "que bajen el volumen.",
        Topic.REFUND: "He pasado su solicitud a nuestro gerente, que gestiona todas las "
        "cuestiones de pagos y se pondrá en contacto con usted.",
        Topic.LOST_PROPERTY: "He pedido a nuestro equipo que revise los objetos perdidos y "
        "le avisaremos en cuanto lo encontremos.",
        Topic.LATE_ARRIVAL: "Gracias por avisarnos. Le guardaremos la habitación y la "
        "recepción le estará esperando.",
        "room_feedback": "Lamentamos que la habitación no haya sido lo que esperaba.",
        "feedback_passed": "He transmitido sus comentarios a nuestro gerente.",
        Topic.EARLY_CHECKIN: "La entrada anticipada depende de que su habitación esté lista, "
        "así que no podemos prometerla, pero le avisaremos en cuanto lo esté.",
        Topic.QUESTION: "Nuestro equipo de recepción le ayudará con mucho gusto y le "
        "responderá en breve.",
        "question_about": 'Sobre su pregunta "{question}", nuestro equipo de recepción le '
        "responderá en breve con los detalles.",
        "moved": "Tal como nos pidió, le hemos trasladado a la habitación {room}.",
        "no_room": "Lo sentimos, en este momento no hay otra habitación adecuada libre, así "
        "que no podemos cambiarle ahora.",
        "closing": "Atentamente, el equipo del hotel",
    },
    "fr": {
        "greeting": "Merci pour votre message.",
        Topic.SAFETY: "Votre sécurité passe avant tout : merci de vous éloigner du problème. "
        "J'ai prévenu le responsable et notre équipe arrive tout de suite.",
        Topic.ROOM_PROBLEM: "Nous sommes désolés pour ce problème dans votre chambre. "
        "J'ai demandé à notre équipe de s'en occuper au plus vite.",
        Topic.NOISE: "Nous sommes désolés pour le bruit. Un membre du personnel va demander "
        "aux clients concernés de faire moins de bruit.",
        Topic.REFUND: "J'ai transmis votre demande à notre responsable, qui traite toutes "
        "les questions de paiement et vous contactera directement.",
        Topic.LOST_PROPERTY: "J'ai demandé à notre équipe de vérifier les objets trouvés et "
        "nous vous préviendrons dès que nous l'aurons retrouvé.",
        Topic.LATE_ARRIVAL: "Merci de nous avoir prévenus. Votre chambre vous attend et la "
        "réception sera là à votre arrivée.",
        "room_feedback": "Nous sommes désolés que la chambre ne corresponde pas à vos attentes.",
        "feedback_passed": "J'ai transmis vos remarques à notre responsable.",
        Topic.EARLY_CHECKIN: "Une arrivée anticipée dépend de la disponibilité de votre "
        "chambre : nous ne pouvons pas la garantir, mais nous vous préviendrons dès qu'elle "
        "sera prête.",
        Topic.QUESTION: "Notre réception se fera un plaisir de vous aider et vous répondra "
        "rapidement.",
        "question_about": "Concernant votre question « {question} », notre réception vous "
        "répondra rapidement avec les détails.",
        "moved": "Comme vous l'avez demandé, nous vous avons installé dans la chambre {room}.",
        "no_room": "Nous sommes désolés, aucune autre chambre adaptée n'est libre pour le "
        "moment, nous ne pouvons donc pas vous changer de chambre maintenant.",
        "closing": "Cordialement, l'équipe de l'hôtel",
    },
    "de": {
        "greeting": "Vielen Dank für Ihre Nachricht.",
        Topic.SAFETY: "Ihre Sicherheit geht vor: Bitte halten Sie Abstand. Ich habe die "
        "Leitung informiert und unser Team ist sofort unterwegs.",
        Topic.ROOM_PROBLEM: "Das Problem in Ihrem Zimmer tut uns leid. Ich habe unser Team "
        "gebeten, sich so schnell wie möglich darum zu kümmern.",
        Topic.NOISE: "Der Lärm tut uns leid. Ein Mitarbeiter wird die betreffenden Gäste "
        "bitten, leiser zu sein.",
        Topic.REFUND: "Ich habe Ihr Anliegen an unsere Leitung weitergegeben, die alle "
        "Zahlungsfragen bearbeitet und sich direkt bei Ihnen meldet.",
        Topic.LOST_PROPERTY: "Ich habe unser Team gebeten, bei den Fundsachen nachzusehen; "
        "wir melden uns, sobald wir es gefunden haben.",
        Topic.LATE_ARRIVAL: "Danke für die Nachricht. Ihr Zimmer bleibt für Sie reserviert "
        "und die Rezeption erwartet Sie.",
        "room_feedback": "Es tut uns leid, dass das Zimmer nicht Ihren Erwartungen entspricht.",
        "feedback_passed": "Ich habe Ihre Anmerkungen an unsere Leitung weitergegeben.",
        Topic.EARLY_CHECKIN: "Ein früherer Check-in hängt davon ab, ob Ihr Zimmer fertig ist; "
        "wir können ihn nicht versprechen, melden uns aber, sobald es bereit ist.",
        Topic.QUESTION: "Unsere Rezeption hilft Ihnen gerne weiter und meldet sich in Kürze.",
        "question_about": "Zu Ihrer Frage „{question}“ meldet sich unsere Rezeption in Kürze "
        "mit den Details.",
        "moved": "Wie gewünscht haben wir Sie in Zimmer {room} umquartiert.",
        "no_room": "Es tut uns leid, derzeit ist kein anderes passendes Zimmer frei, daher "
        "können wir Sie im Moment nicht umziehen lassen.",
        "closing": "Mit freundlichen Grüßen, Ihr Hotelteam",
    },
}
"""Reply sentences per language and topic. None of them promises money back, and none promises
something the program does not do (a repair, an early room, a move)."""

_TOPIC_ORDER: tuple[Topic, ...] = (
    Topic.SAFETY, Topic.ROOM_PROBLEM, Topic.NOISE, Topic.REFUND, Topic.LOST_PROPERTY,
    Topic.LATE_ARRIVAL, Topic.EARLY_CHECKIN, Topic.QUESTION,
)  # fmt: skip
"""Order of sentences in a reply: the most urgent first."""


def compose_reply(
    topics: set[Topic],
    language: str,
    *,
    repair: bool = False,
    question: str | None = None,
) -> str:
    """Build a reply from templates: greeting, one sentence per topic, closing.

    The text only promises what the program does: "our team will look at it" only when a
    repair is sent, otherwise the complaint is passed to the manager.

    Args:
        topics: topics of the message.
        language: "en", "es", "fr" or "de" (anything else falls back to English).
        repair: True when a repair is sent for this message.
        question: the guest's question, mentioned in the reply when given.
    """
    lines = _TEMPLATES.get(language, _TEMPLATES["en"])  # sentences in that language
    parts = [lines["greeting"]]  # reply sentences in order
    for topic in _TOPIC_ORDER:
        if topic not in topics:
            continue
        if topic is Topic.ROOM_PROBLEM and not repair:
            parts.append(lines["room_feedback"])
            if Topic.REFUND not in topics:  # the refund sentence already names the manager
                parts.append(lines["feedback_passed"])
        elif topic is Topic.QUESTION and question:
            parts.append(lines["question_about"].format(question=question))
        else:
            parts.append(lines[topic])
    return " ".join(parts + [lines["closing"]])


def safe_reply(topics: set[Topic], language: str, *, repair: bool = False) -> str:
    """A reply that is always acceptable; used when an LLM reply fails the checks."""
    return compose_reply(topics, language, repair=repair)


def add_move_outcome(text: str, language: str, room: int | None) -> str:
    """Add the result of a room-change request to a reply, before its closing line.

    Args:
        text: the reply drafted when the message was read.
        language: the reply's language.
        room: the room the guest was moved to, or None when no room was free.
    """
    lines = _TEMPLATES.get(language, _TEMPLATES["en"])  # sentences in that language
    sentence = lines["moved"].format(room=room) if room is not None else lines["no_room"]
    closing = lines["closing"]  # insert before it when the reply ends with it
    if text.endswith(closing):
        return f"{text[: -len(closing)].rstrip()} {sentence} {closing}"
    return f"{text.rstrip()} {sentence}"


# ====================================================================== the notice
_ROOM_RE = re.compile(r"\b([1-4]0[1-5])\b")  #: a room number of this hotel
_TIME_RE = re.compile(r"\b(\d{1,2}:\d{2}\s*(?:[ap]\.?m\.?)?)", re.IGNORECASE)  #: a time
_DURATION_RE = re.compile(r"for\s+(\w+)\s+hours?", re.IGNORECASE)  #: "for one hour"
_FLOOR_RE = re.compile(r"floor\s+(\w+)|(\w+)\s+floor", re.IGNORECASE)  #: "floor 2" / "second floor"


def read_notice(text: str) -> NoticeGoal:
    """Translate a notice into policy building blocks using patterns seen so far.

    Recognised: rooms that must be empty/clean at a time for a duration; rooms or a floor
    closed / out of service; fewer cleaners; repair person unavailable. Anything else is
    returned with understood=False so the caller knows rules could not read it.
    """
    lowered = text.lower()  # case-insensitive matching
    times = [parse_optional(t) for t in _TIME_RE.findall(text)]  # every time mentioned
    times_found = [t for t in times if t is not None]  # readable ones
    start = times_found[0] if times_found else None  # first time = when it applies
    duration_match = _DURATION_RE.search(text)
    hours = _number(duration_match.group(1)) if duration_match else None  # length of the window
    end = times_found[1] if len(times_found) > 1 else (start + 60 * (hours or 1) if start else None)
    rooms = sorted({int(r) for r in _ROOM_RE.findall(text)})  # rooms mentioned
    goal = NoticeGoal(source="rules", deadline=format_minutes(start) if start else None)

    floor_rooms: list[int] = []  # rooms of a closed floor
    if (match := _FLOOR_RE.search(lowered)) and _has(
        lowered, ("closed", "out of service", "no guests")
    ):
        floor = _number(match.group(1) or match.group(2) or "")
        if floor in FLOORS:
            floor_rooms = [floor * 100 + n for n in range(1, ROOMS_PER_FLOOR + 1)]

    if start is None or end is None:
        goal.understood = False
        goal.summary = "rules found no time in the notice"
        return goal
    window_start, window_end = format_minutes(start), format_minutes(end)

    if rooms and _has(lowered, ("empty", "vacant", "clean")):
        goal.require_empty_clean.append(TimeWindow(rooms=rooms, start=window_start, end=window_end))
        goal.summary = f"rooms {rooms} empty and clean {window_start}-{window_end}"
    elif (rooms or floor_rooms) and _has(
        lowered, ("closed", "out of service", "no guests", "unavailable")
    ):
        goal.block_rooms.append(
            TimeWindow(rooms=rooms or floor_rooms, start=window_start, end=window_end)
        )
        goal.summary = f"rooms {rooms or floor_rooms} closed {window_start}-{window_end}"
    elif _has(lowered, ("cleaner",)) and (count := re.search(r"(\w+)\s+cleaners?", lowered)):
        cleaners = _number(count.group(1))
        if cleaners is not None:
            goal.cleaner_capacity.append(
                CleanerWindow(cleaners=cleaners, start=window_start, end=window_end)
            )
            goal.summary = f"{cleaners} cleaner(s) {window_start}-{window_end}"
    elif _has(lowered, ("repair",)):
        goal.repair_unavailable.append(TimeWindow(rooms=rooms, start=window_start, end=window_end))
        goal.summary = f"no repairs {window_start}-{window_end}"
    else:
        goal.understood = False
        goal.summary = "rules could not match the notice to a building block"
    return goal
