#!/usr/bin/env python3
"""
Module:  quiz_session.py
Purpose: The quiz's words and state: what counts as an answer, a skip, or a way out.
Author:  LB
Date:    2026-12-26 (split out of core.py; the code itself is older)

Pure functions of a string and one dataclass. `engine/quiz_mode.py` runs the quiz itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Ways of saying "stop quizzing me". A family rather than one string, because `tiny.en` will
# not reliably produce "exit quiz" — it turned "What is the date?" into "What is today?" and
# "Set a timer" into "at a timer". A lock with one exact exit phrase is a lock LB gets stuck
# inside, and the way out must not depend on the transcript being perfect.
_QUIZ_EXITS = (
    "exit quiz", "quit quiz", "stop quiz", "end quiz", "leave quiz", "exit the quiz",
    "stop the quiz", "end the quiz", "quit the quiz", "stop quizzing", "no more questions",
    "im done", "i'm done", "i am done", "am done", "thats all", "that's all",
    "stop testing me", "no more quiz", "get me out",
)

# Single words that mean "out" on their own. Matched as WHOLE WORDS, unlike the phrases above:
# "exit" as a substring would fire inside "excited", and a quiz that drops out when you say
# you are excited about something is worse than one that needs a clearer word.
_QUIZ_EXIT_WORDS = ("exit", "quit", "enough", "stop", "escape")

QUIZ_CHIP = "QUIZ MODE — say 'exit quiz' to stop"

# Ways of asking to be told MORE about the answer just given. **This is the only door in the
# quiz that a network call is behind**, and it is deliberately narrow: LB asked for the marking
# to be internal and the model to be reached only when he asks for a further explanation, so
# anything that is not clearly such a request is treated as an answer to the next question.
#
# Matched as phrases, not single words, for exactly the opposite reason `_QUIZ_EXITS` accepts
# bare words. The exit is loose because being trapped in a mode is worse than dropping one
# answer. This is tight because a false positive spends a request off a 20-a-day tier and skips
# a question he was midway through answering.
_QUIZ_EXPLAIN = (
    "explain that", "explain it", "explain this", "explain why", "explain the answer",
    "explain further", "explain more", "more detail", "in more detail", "tell me more",
    "why is that", "why is it", "why that", "how come", "how did you get",
    "how do you get", "how does that work", "walk me through", "show me the working",
    "show your working", "i dont understand", "i do not understand", "i dont get it",
    "i do not get it", "go deeper", "elaborate", "expand on that", "what do you mean",
)

# "Next question", "skip this one", "pass". Distinct from not knowing the answer: this asks to
# MOVE ON without being marked, where "I don't know" is an answer and is marked as one.
_QUIZ_SKIP = ("skip", "skip this", "skip it", "skip this one", "next question", "next one",
              "move on", "another one", "another question", "come back to that",
              "come back to this")

# "How am I doing?" mid-quiz, answered off the session's own tally. No model, no route.
_QUIZ_SCORE = ("how am i doing", "whats my score", "what is my score", "how many have i got",
               "how many did i get", "score so far", "how am i getting on", "my score")


# ---------------------------------------------------------------------------------------
# Committing an answer. 2026-09-06.
#
# LB, asked how the quiz should decide he has finished answering, chose: *"you say when you're
# ready."* Nothing is marked until he says so. A pause is then never mistaken for an answer,
# and — the case that actually matters — muttering through a derivation out loud is not marked
# as one either. "Okay so one over 4.7k plus one over 4.7k" is a man thinking, and the machine
# used to mark it wrong and move on.
#
# Two shapes, because both are things people say and refusing either would be a trap:
#
#   "my answer is 2x"     the answer arrives with the phrase.   -> graded immediately
#   "ready" / "got it"    the phrase arrives first.             -> the NEXT utterance is it
#
# Only active while `[quiz] commit_required` is on, which is the default for VOICE and off for
# typing — see `Engine.__init__`.
# ---------------------------------------------------------------------------------------

# The answer carried in the same breath. A REGEX and not a phrase tuple, because the payload has
# to be sliced out of the ORIGINAL text: `_matches` normalises through
# `re.sub(r"[^a-z0-9' ]+", " ", ...)`, which would turn "V = I times R" into "v i times r" and
# hand the grader an answer with its equals sign removed. The prefix is matched loosely; what
# follows it is passed through untouched.
#
# Longest alternatives first — "my final answer is" has to win against "answer is", or the
# payload keeps the word "final" and the grader marks it wrong.
_COMMIT_CARRY = re.compile(
    r"^\s*(?:"
    r"my\s+final\s+answer\s+is|my\s+answer\s+is|the\s+answer\s+is|final\s+answer\s+is|"
    r"answer\s+is|"
    r"i(?:['’]|\s+wi)?ll\s+go\s+with|i\s+go\s+with|going\s+with|"
    r"i(?:['’]|\s+wi)?ll\s+say|"
    r"i(?:['’]|\s+wi)?ll\s+choose|i\s+choose|"
    r"i(?:['’]|\s+wi)?ll\s+pick|i\s+pick"
    r")\s*[:,]?\s+(?P<body>\S.*)$",
    re.I)

# The bare signal: he has it, but has not said it yet.
#
# **"i'm done" is deliberately NOT here.** It is already in `_QUIZ_EXITS`, which is checked
# first, so it ends the quiz — and that ordering is not changed. The exit family is loose on
# purpose ("being trapped in a mode is worse than dropping one answer"), and quietly stealing
# one of its phrases for a new meaning would break the way out. Bare "done" is fine: it is not
# in the exit family and cannot reach it.
_QUIZ_COMMIT_BARE = ("ready", "i'm ready", "im ready", "i am ready", "i've got it",
                     "ive got it", "i have it", "got it", "done", "finished",
                     "that's my answer", "thats my answer", "final answer", "thats it",
                     "that's it")

# What he says into a pause, when he has been quiet long enough that saying nothing would start
# to read as the machine having crashed.
#
# **Three words.** Speaking holds `MicGate.speaking` plus `gate_tail_s`, so every syllable here
# is a syllable he is not being heard through — a nudge that arrives just as he starts answering
# eats the start of his answer. A long reassurance is a long deafness.
_QUIZ_NUDGE = ("Take your time.", "No rush.", "Still with you.")


def _commit_payload(text: str) -> str:
    """The answer carried by a commit phrase, or "" when there is none.

    Sliced out of the original text rather than a normalised copy, so "my answer is V = I R"
    keeps its equals sign for `quiz_grade._sympy_verdict` to read.
    """
    found = _COMMIT_CARRY.match(text or "")
    return found.group("body").strip() if found else ""


@dataclass
class QuizSession:
    """One run of the quiz. What `mode == "quiz"` is holding while it is on.

    Replaces the single `quiz_item` attribute, which could hold the current question and
    nothing else — so nothing could stop the same question being asked twice in a row, nothing
    could tell LB how he had done, and "explain that" had no way to know what "that" was.

    Args:
        subject:  the deck he asked for, or "" for the whole bank. Fixed for the session:
                  "quiz me on calculus" means calculus until he leaves and asks for something
                  else.
        item:     the question on the table now.
        asked:    ids already put to him, so `quiz_bank.pick` does not repeat itself.
        answered: how many he has actually answered — skips do not count.
        score:    running total. A partial credit is worth half, and `Grade.scored` says so.
        last_item:  the question just marked, and
        last_grade: how it was marked. Both held so that "explain that", said AFTER the next
                    question has been asked, explains the one he means rather than the one on
                    the table. Getting this wrong would explain a question he has not yet had a
                    chance to answer, which is the quiz spoiling itself.
        awaiting:   "commit" while waiting for LB to say he is ready, "answer" once he has said
                    it and the next thing he says is the answer. Only meaningful while
                    `[quiz] commit_required` is on; otherwise it stays "answer" forever, which
                    is exactly the behaviour before 2026-09-06.
        silences:   consecutive TURNS that heard nothing at all. Reset by any utterance, even
                    one ignored as thinking-aloud, because a man muttering is a man still there.
                    Bounded by `[quiz] idle_turns` — this is what stops a forgotten session
                    holding the microphone open on an empty room.
        ignored:    consecutive utterances that carried no commit phrase. Bounded by
                    `[quiz] nudge_after_ignored`, after which he says the phrase out loud once.
                    Without this a mis-transcribed "my answer is" leaves LB answering into a
                    machine that will never mark him, with no feedback at all.
    """

    subject: str = ""
    item: object | None = None
    asked: set = field(default_factory=set)
    answered: int = 0
    score: float = 0.0
    last_item: object | None = None
    last_grade: object | None = None
    last_answer: str = ""
    awaiting: str = "commit"
    silences: int = 0
    ignored: int = 0

    def tally(self) -> str:
        """The score, as a sentence. "" before anything has been answered."""
        if not self.answered:
            return ""
        rounded = f"{self.score:.1f}".rstrip("0").rstrip(".")
        return f"{rounded} out of {self.answered}"


def _matches(text: str, phrases: tuple) -> bool:
    """True when `text` is one of `phrases`, or clearly starts or ends with one.

    Not a bare `in`: "explain that" appearing inside a long answer to a philosophy question is
    LB answering, not LB asking to be taught. Containment is allowed only for a short utterance,
    where there is nothing else it could be.
    """
    flat = re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower())
    flat = re.sub(r"\s+", " ", flat).strip()
    if not flat:
        return False
    if any(flat == p for p in phrases):
        return True
    if len(flat.split()) <= 8:
        return any(flat.startswith(p) or flat.endswith(p) or f" {p} " in f" {flat} "
                   for p in phrases)
    return False


# "quiz me on calculus", "test me on chapter 3 of philosophy", "ask me some circuits questions".
# The subject is whatever follows, cleaned of the words that are part of the request rather than
# part of the subject.
_QUIZ_SUBJECT = re.compile(
    r"\b(?:on|about|from|in|over|with|regarding)\s+(?P<subject>.+?)\s*$", re.I)

_SUBJECT_NOISE = re.compile(
    r"\b(?:please|stuff|things|material|questions?|topics?|chapter\s*\d*|unit\s*\d*|"
    r"section\s*\d*|my|the|some|of|a|an|for|class|course|homework|notes?|today|now)\b", re.I)


def quiz_subject_of(text: str) -> str:
    """The subject LB named, or "" when he named none.

    "Quiz me on calculus" -> "calculus". "Test me" -> "". "Quiz me on some of my philosophy
    material" -> "philosophy", because the words that are part of the ASKING are stripped and
    only the subject is left.

    Returning "" is a perfectly good answer and means the whole bank — `quiz_bank.resolve_subject`
    is what turns whatever comes out of here into a deck that exists, and it also returns "" when
    it cannot tell, so an unrecognised subject widens to everything rather than failing.
    """
    match = _QUIZ_SUBJECT.search((text or "").strip())
    if not match:
        return ""
    subject = _SUBJECT_NOISE.sub(" ", match.group("subject"))
    subject = re.sub(r"[^A-Za-z0-9 ]+", " ", subject)
    return re.sub(r"\s+", " ", subject).strip()


def _is_quiz_exit(text: str) -> bool:
    """True if `text` asks to leave quiz mode.

    Looser than the yes/no matcher, and deliberately so. The failure modes are not symmetric:
    a false positive drops one answer and LB asks to be quizzed again, while a false negative
    traps him in a loop that keeps asking questions — with `tiny.en` between him and the exit.
    `main.py` accepted exactly one phrase, which was safe to type and would not have survived
    being spoken.

    `Engine.leave_quiz()` is the escape that does not depend on being heard at all.
    """
    flat = re.sub(r"[^a-z0-9' ]+", " ", text.lower())
    flat = re.sub(r"\s+", " ", flat).strip()
    if any(phrase in flat for phrase in _QUIZ_EXITS):
        return True
    return any(re.search(rf"(?<![a-z0-9]){w}(?![a-z0-9])", flat) for w in _QUIZ_EXIT_WORDS)


# ---------------------------------------------------------------------------------------
# Saying a question out loud, and putting it on screen
#
# Two forms of every question, for the reason `engine/response.py` gives: speech is heard once
# at ~160 words per minute and a card is read at leisure. A multiple-choice question is the
# sharpest case of it in the repo — four options is a lot to hold from one hearing, and the
# letters mean nothing without their text, so both halves carry all four.
# ---------------------------------------------------------------------------------------

def _speakable_question(item, options: bool = True) -> str:
    """The question as it should be READ ALOUD.

    Args:
        item:    the `QuizItem`.
        options: include the lettered options. True everywhere a question is ASKED, because
                 the letters mean nothing without their text and he has one hearing of them.

                 False for a RE-READ into a pause — `Engine.quiz_silence_line(2)`. He has
                 already heard the options once and they are on the card in front of him;
                 reading four of them again is about twenty seconds of speech at the measured
                 160 wpm, and it would arrive just as he was about to answer.
    """
    from orchestrator.math_notation import to_speech

    # Through `to_speech` because Piper reads "sin" as the English noun, so a trig question
    # arrived as a sentence about wrongdoing. LB, 2026-09-12: the questions were hard to
    # follow "because of how it's displayed and spoken". This is the spoken half.
    text = to_speech(getattr(item, "question", "") or "")
    choices = getattr(item, "choices", {}) or {}
    if not choices or not options:
        return text
    spoken = ". ".join(f"{letter}, {to_speech(body)}" for letter, body in sorted(choices.items()))
    return f"{text} Your options are: {spoken}."


def _question_card(item, scope: str = "") -> str:
    """The question as Markdown, for the chat panel."""
    from orchestrator.math_notation import to_unicode

    # `to_unicode` BEFORE the markdown wrapper, never after: it converts "*" between operands
    # and the "**Q:**" added here is emphasis, not multiplication.
    lines = [f"**Q:** {to_unicode(getattr(item, 'question', ''))}"]
    choices = getattr(item, "choices", {}) or {}
    if choices:
        lines.append("")
        lines += [f"- **{letter})** {to_unicode(body)}" for letter, body in sorted(choices.items())]

    # Where it came from, because a question LB thinks is wrong is one he will want to check
    # against the paper — and "page 4 of the review packet" is what makes that a ten-second job
    # rather than a hunt.
    source = getattr(item, "source", "")
    if source:
        page = getattr(item, "page", 0)
        lines += ["", f"*{source}{f', page {page}' if page else ''}*"]
    elif scope:
        lines += ["", f"*{scope}*"]
    return "\n".join(lines)


def _mark_title(result) -> str:
    """The card heading for a marked answer, so the verdict is visible without reading it."""
    return {"correct": "Correct", "partial": "Partly right",
            "incorrect": "Not quite"}.get(getattr(result, "verdict", ""), "Marked")


def _marking_card(item, result) -> str:
    """What was asked, what the answer was, and how it was marked — as Markdown."""
    from orchestrator.math_notation import to_unicode

    # The ANSWER matters as much as the question here — the trig deck stores one as
    # "0 < sin(t) < √2√(1 - cos(t)) < t", which is the line LB is checking his own work
    # against.
    lines = [f"**Q:** {to_unicode(getattr(item, 'question', ''))}", "",
             f"**Answer:** {to_unicode(getattr(item, 'answer', ''))}", "",
             getattr(result, "why", "")]
    if getattr(result, "verdict", "") != "correct":
        lines += ["", "*Say 'explain that' for the working.*"]
    return "\n".join(lines)


def _bank_card() -> str:
    """The question bank as a Markdown table. Shown when a subject does not exist."""
    from tools.quiz_bank import deck_sizes

    sizes = deck_sizes()
    if not sizes:
        return ("The question bank is empty.\n\nUpload a practice quiz or a question-and-answer "
                "PDF with the paperclip and tell me to file it as a **quiz**.")
    lines = ["| Subject | Questions |", "| --- | --- |"]
    lines += [f"| {name} | {count} |" for name, count in sizes.items()]
    return "\n".join(lines)
