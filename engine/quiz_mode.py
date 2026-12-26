#!/usr/bin/env python3
"""
Module:  quiz_mode.py
Purpose: Running a quiz: asking, marking, explaining, and letting LB out.
Author:  LB
Date:    2026-12-26 (split out of core.py; the code itself is older)

A mixin for `engine.core.Engine`. The phrases and `QuizSession` are in `engine/quiz_session.py`.
"""

from __future__ import annotations

import logging
import random
import time

from engine.quiz_session import (
    _QUIZ_COMMIT_BARE, _QUIZ_EXPLAIN, _QUIZ_NUDGE, _QUIZ_SCORE, _QUIZ_SKIP, QUIZ_CHIP,
    QuizSession, _bank_card, _commit_payload, _is_quiz_exit, _mark_title, _marking_card,
    _matches, _question_card, _speakable_question, quiz_subject_of,
)
from engine.response import Card, CardKind, Response
from engine.split import split
from engine.turn_state import Turnlog
from router import AgentRoute

LOG = logging.getLogger("oddball.engine")


class QuizModeMixin:
    """The part of `Engine` that runs a quiz. Uses `self.quiz` and `self.mode`."""

    # --- quiz --------------------------------------------------------------------------
    #
    # ## The rule this whole section is built around
    #
    # LB, 2026-09-02: *"Make sure the question and answer knowledge is internal so it does not
    # have to use an outside AI bot unless I ask for a further explanation of an answer."*
    #
    # Before that, `_quiz_turn` called `agents/quiz_agent.evaluate_quiz_answer` — a Gemini
    # invoke — on **every single answer**. Ten questions was ten requests against a tier
    # counted in requests at 20 per model name per day (D3), spent deciding whether "V = I R"
    # matches "V = I * R". Revising for twenty minutes took the router, the persona agent and
    # the firmware agent down with it for the rest of the day.
    #
    # So: `tools/quiz_grade.grade` marks, locally, for nothing. `_explain_quiz` is the only
    # path out to a model, it runs only on an explicit request, and even then it serves the
    # deck's own stored explanation first and calls the model only when there is none.

    def _enter_quiz(self, text: str, t: Turnlog) -> Response:
        """Start a quiz. The subject, if he named one, comes out of what he said."""
        from tools.quiz_bank import deck_sizes, pick, resolve_subject
        from tools.quiz_manager import bank_summary

        asked_for = quiz_subject_of(text)
        subject = resolve_subject(asked_for)

        # He named a subject and there is no deck for it. Answered rather than silently widened
        # to the whole bank: being asked about circuits after asking for philosophy is the kind
        # of wrong that looks like the machine ignoring him, and the fix — upload the paper —
        # is one he can act on immediately.
        if asked_for and not subject:
            t.extras.append(f"quiz: no deck for {asked_for!r}")
            return Response(
                speech=f"I have no questions on {asked_for}. {bank_summary()}",
                cards=[Card(CardKind.MARKDOWN, "Question bank", _bank_card())],
                route=AgentRoute.QUIZ.value,
                raw=f"No deck for {asked_for!r}.\n\n{bank_summary()}")

        item = pick(subject)
        if item is None:
            t.extras.append("quiz: empty bank")
            return Response(speech=bank_summary(),
                            cards=[Card(CardKind.MARKDOWN, "Question bank", _bank_card())],
                            route=AgentRoute.QUIZ.value, raw=bank_summary())

        sizes = deck_sizes()
        pool = sizes.get(subject, 0) if subject else sum(sizes.values())

        self.mode = "quiz"
        self.quiz = QuizSession(subject=subject, item=item, asked={item.id})
        t.extras.append(f"entered quiz ({subject or 'all subjects'}, {pool} available)")

        scope = f"{subject} — {pool} question(s)" if subject else f"{pool} question(s)"
        opening = f"Quiz time, {subject}." if subject else "Quiz time."

        # The pacing is set ONCE, here, rather than nagged before every question. He is told the
        # rule at the start and then left alone with it — which is the whole point of the
        # change, and a reminder attached to each question would undo it.
        #
        # Only said when the rule is actually in force. Typed mode does not require a commit
        # phrase (Enter is already an end marker), and promising one there would be a lie.
        if self._quiz_commit:
            how = ("Take your time on these — I'll wait. Say 'ready' when you have an answer, "
                   "or just say 'my answer is' and then your answer. Say 'exit quiz' to stop, "
                   "or 'explain that' after an answer.")
        else:
            how = ("Say 'exit quiz' whenever you want to stop, or 'explain that' after an "
                   "answer.")

        return Response(
            speech=f"{opening} {how} First question: {_speakable_question(item)}",
            cards=[Card(CardKind.MARKDOWN, QUIZ_CHIP, _question_card(item, scope))],
            route=AgentRoute.QUIZ.value,
            raw=f"Entering quiz mode ({scope}).\n\n{_question_card(item, scope)}")

    def _quiz_turn(self, text: str, t: Turnlog) -> Response:
        """One utterance while the quiz lock is on. Marked HERE, on this machine.

        The order of the checks is the behaviour, and each one sits above the marking for a
        reason: leaving, being taught, asking the score and skipping are all things LB says
        that are *not* answers, and marking them as answers would be the machine not listening.

            exit / explain / score / skip     unchanged, and still above everything
              |
              +-- awaiting == "answer"        this utterance is the answer, whole
              +-- "I don't know"              an answer too; graded, not ignored
              +-- "my answer is 2x"           graded as "2x" — payload sliced, not normalised
              +-- "ready" (bare)              marks nothing, opens the door, "Go ahead."
              +-- anything else               THINKING ALOUD. Silence. Nothing marked.

        The last row is what `[quiz] commit_required` buys, and it is the whole of LB's
        request. Before it, the next thing he said after a question was graded as his answer to
        it — so working a derivation out loud was marked wrong and the quiz moved on while he
        was still doing the arithmetic. The commit stage only runs when that setting is on,
        which is true for VOICE and false for typing: Enter is already an end marker.
        """
        t.route = "quiz"
        if self.quiz is None:                          # defensive: mode on, session gone
            self.quiz = QuizSession()

        # He said SOMETHING, so he has not walked away. Reset before any of the branches below,
        # including the ones that ignore what he said — a man muttering through a derivation is
        # a man still sitting there, and `quiz_heard_nothing` must not count him out.
        self.quiz.silences = 0

        if _is_quiz_exit(text):
            return self._leave_quiz_reply(t)

        # Above skipping and marking, because "explain that" is a request about the answer
        # ALREADY given, and reading it as a new answer would mark him wrong for asking a
        # question. This is the one branch that can reach a model.
        if _matches(text, _QUIZ_EXPLAIN):
            return self._explain_quiz(t)

        if _matches(text, _QUIZ_SCORE):
            t.extras.append("quiz: score")
            tally = self.quiz.tally() or "nothing yet — you have not answered one"
            return Response(speech=f"You are on {tally}.", route="quiz",
                            raw=f"Score: {tally}.")

        if _matches(text, _QUIZ_SKIP):
            return self._next_quiz_question(t, prefix="Skipping that one.", skipped=True)

        item = self.quiz.item
        if item is None:
            return self._next_quiz_question(t, prefix="Let me put a question to you.")

        # ---- THE COMMIT STAGE. Nothing below this point runs until LB says he is ready. ----
        #
        # Sits BELOW exit, explain, score and skip on purpose: those are all things he says
        # that are not answers, and they must keep working whether or not he has committed.
        # It sits ABOVE the marking because its whole job is to decide what gets marked.
        from tools.quiz_grade import looks_like_pass                  # noqa: PLC0415

        answer = text
        if self._quiz_commit and self.quiz.awaiting == "commit":
            carried = _commit_payload(text)
            if carried:
                # "My answer is 2x" — the phrase and the answer arrived together.
                answer = carried
            elif _matches(text, _QUIZ_COMMIT_BARE):
                # "Ready" — he has it but has not said it. Mark nothing; open the door.
                self.quiz.awaiting = "answer"
                self.quiz.ignored = 0
                t.extras.append("quiz: committed, waiting for the answer")
                return Response(speech="Go ahead.", route="quiz", raw="Go ahead.")
            elif looks_like_pass(text):
                # "I don't know" is an ANSWER and is marked as one — `grade` has a branch for
                # it that replies "No problem. The answer is..." A shrug is not thinking aloud,
                # and making him say "my answer is I don't know" would be absurd.
                pass
            else:
                # Thinking out loud. Not an answer, not a command, not marked.
                return self._quiz_thinking(t)

        # He committed on a previous turn and this utterance is the answer, whole.
        if self.quiz.awaiting == "answer":
            self.quiz.awaiting = "commit"

        # THE MARKING. No network, no key, no quota. `grade` never raises — its own failure
        # path returns an "I could not mark that" verdict rather than an exception, because an
        # exception here would drop him out of quiz mode entirely.
        from tools.memory_manager import add_message
        from tools.quiz_grade import grade

        # The ORIGINAL utterance goes into the conversation memory, not the sliced payload:
        # what he actually said was "my answer is 2x", and a history that records "2x" is a
        # history of something nobody said.
        add_message("user", text)
        t0 = time.monotonic()
        result = grade(item, answer)
        t.agent_s = time.monotonic() - t0
        t.extras.append(f"marked locally: {result.verdict} ({result.method})")

        self.quiz.answered += 1
        self.quiz.score += result.scored
        self.quiz.ignored = 0
        self.quiz.last_item, self.quiz.last_grade = item, result
        self.quiz.last_answer = answer

        # `result.why` is the whole sentence and already states the verdict. Prefixing another
        # verdict word on top produced "Correct. Correct — B, act only on maxims..." and
        # "Not quite. Not quite. The answer is..." in the first end-to-end run — said out loud,
        # a stutter. The verdict still appears visually, as the marking card's title.
        marking = result.why
        add_message("assistant", marking)

        return self._next_quiz_question(t, prefix=marking, marked=result, answered=item)

    def _quiz_thinking(self, t: Turnlog) -> Response:
        """He is working it out aloud. Say nothing, mark nothing, keep listening.

        This is the branch `[quiz] commit_required` exists to create. Before it, the next thing
        LB said after a question was graded as his answer to it — so "okay so one over 4.7k
        plus one over 4.7k" was marked wrong, and the quiz moved on while he was still working.

        **The reply is an empty `speech`, which `engine/turn.py::_deliver` reads as "say
        nothing".** Not a filler line: speaking holds the microphone gate shut, so a reply here
        would deafen him to the very next thing he says, which is the thing he is working
        towards. The right answer to a man thinking is silence.

        The one exception is the reminder, and it is a trap-door rather than a feature. If
        `base.en` mis-hears "my answer is", every utterance lands here and he is answering into
        a machine that will never mark him, with nothing on screen or in the air to say why.
        After `[quiz] nudge_after_ignored` of them he is told the phrase — once, not every time,
        because interrupting him is the behaviour this whole change removes.
        """
        session = self.quiz
        session.ignored += 1
        t.extras.append(f"quiz: thinking aloud ({session.ignored})")

        if self._quiz_nudge_after and session.ignored == self._quiz_nudge_after:
            session.ignored = 0
            t.extras.append("quiz: reminded him of the phrase")
            line = "Say 'ready' when you have it, or 'my answer is' and then your answer."
            return Response(speech=line, route="quiz", raw=line)

        return Response(speech="", route="quiz", raw="")

    def quiz_silence_line(self, attempt: int) -> "str | None":
        """What he says into a silent quiz turn — or None to say nothing at all.

        Called from `engine/turn.py::_silence_line`, which owns the decision for every OTHER
        kind of silence. This one is quiz-specific for a reason: the generic answer is the
        greeting, "What's up LB?", and asking a man in the middle of long division what he
        wants is the single most annoying thing this machine currently does. It is the exact
        behaviour LB reported: *"i need time to answer the question."*

        Args:
            attempt: 1 for the first silent capture of a turn, 2 for the one after it.

        Returns:
            Attempt 1 — three words, at most. Speaking holds `MicGate.speaking` plus
            `gate_tail_s`, so every syllable is one he is not being heard through; a nudge that
            lands as he starts answering eats the start of his answer.

            Attempt 2 — the question again, **stem only, never the options.** Reading four MCQ
            options a second time is twenty seconds of speech at the measured 160 wpm, to
            deliver something already sitting on the card in front of him, and it would arrive
            just as he was about to answer.

            None once the session has been silent for `[quiz] idle_turns` — at which point
            `quiz_heard_nothing` is about to close the session, and a nudge would be the
            machine talking to an empty room on its way out.
        """
        session = self.quiz
        if session is None or session.item is None:
            return None
        # Close to giving up: `quiz_heard_nothing` is counting, and one more silent turn ends
        # the session. Do not spend a line on it.
        if self._quiz_idle_turns and session.silences >= self._quiz_idle_turns - 1:
            return None
        if attempt <= 1:
            return random.choice(_QUIZ_NUDGE)
        return f"The question again. {_speakable_question(session.item, options=False)}"

    def quiz_heard_nothing(self) -> bool:
        """A turn ended without a word while a quiz was open. True to keep waiting.

        Called from `engine/conversation.py::turn_finished`, which is the only place that knows a
        turn heard nothing — `_quiz_turn` is by definition never reached without an utterance.

        **This deliberately keeps the conversation window open on an UNANSWERED turn**, which
        the rule in `turn_finished` exists to forbid, so the exception has to argue for itself.

        That rule is there because a silent room would otherwise hold the microphone open
        indefinitely. **A quiz session cannot be opened by silence.** It is entered by an utterance that was heard,
        found credible, routed, and answered with a question. The silence here is a question
        being worked on, not a room that made a noise.

        Bounded, and it has to be, because two minutes of a man thinking and two minutes of an
        empty room are the same recording. On the limit the session ENDS — through
        `leave_quiz`, which has existed since 2026-08-19 as the documented escape hatch and
        was called from nowhere in the repo until today. That is how a quiz became a mode with
        exactly one exit, and that exit a phrase `base.en` had to hear correctly first.

        Returns:
            True while the quiz should keep listening. False once it has given up, at which
            point the mode is already back to "normal".
        """
        session = self.quiz
        if self.mode != "quiz" or session is None or session.item is None:
            return False

        session.silences += 1
        # 0 means never give up. Legal, configured, and not recommended — see config.
        if not self._quiz_idle_turns:
            return True
        if session.silences < self._quiz_idle_turns:
            LOG.info("quiz: silent turn %d of %d — still waiting",
                     session.silences, self._quiz_idle_turns)
            return True

        LOG.info("quiz: %d silent turns — closing the session", session.silences)
        self.leave_quiz()
        return False

    def _next_quiz_question(self, t: Turnlog, prefix: str = "", skipped: bool = False,
                            marked=None, answered=None) -> Response:
        """Put the next question up, carrying whatever was said about the last one."""
        from tools.quiz_bank import load_all, load_deck, pick

        session = self.quiz
        if skipped and session.item is not None:
            # A skipped question is still marked as ASKED, so it does not come straight back
            # round. He skipped it; asking it again next is the machine arguing with him.
            session.asked.add(getattr(session.item, "id", ""))
            t.extras.append("quiz: skipped")

        # Going round again, ANNOUNCED. `quiz_bank.pick` wraps silently once every question has
        # been asked, which is the right behaviour for a drill and the wrong thing to do without
        # saying so: the first end-to-end run re-asked question 2 straight after question 3 with
        # no explanation, and that reads as the bug the old `random.choice` actually had.
        pool = load_deck(session.subject) if session.subject else load_all()
        if pool and all(i.id in session.asked for i in pool):
            # The question just answered stays excluded, so "round again" never begins with the
            # one still fresh in his ears.
            session.asked = {getattr(session.item, "id", "")}
            where = f" on {session.subject}" if session.subject else ""
            prefix = (f"{prefix} That is every question I have{where} — going round again."
                      ).strip()
            t.extras.append("quiz: wrapped")

        item = pick(session.subject, exclude=session.asked)
        cards: list[Card] = []

        # The marking goes on screen as well as into the air, because speech is heard once at
        # ~160 words per minute (D32) and an answer he got wrong is exactly the thing worth
        # reading twice. The rule in `engine/response.py`: never let a fact live only in speech.
        if marked is not None and answered is not None:
            cards.append(Card(CardKind.MARKDOWN, _mark_title(marked),
                              _marking_card(answered, marked)))

        if item is None:
            # The bank is EMPTY — the wrap above means exhaustion can no longer land here, so
            # this is the deck having been deleted underneath a running session. Not an error,
            # and not a reason to drop him out of the mode: he can upload a paper and carry on.
            session.item = None
            tally = session.tally()
            done = f" You finished on {tally}." if tally else ""
            speech = (f"{prefix} I have run out of questions — there is nothing left in that "
                      f"subject.{done} Upload a practice quiz and I can keep going.")
            return Response(speech=speech.strip(), cards=cards, route="quiz",
                            raw=f"{prefix}\n\nNo questions left.{done}")

        session.item = item
        session.asked.add(item.id)
        scope = session.subject or "all subjects"
        cards.append(Card(CardKind.MARKDOWN, QUIZ_CHIP, _question_card(item, scope)))

        speech = f"{prefix} Next question: {_speakable_question(item)}".strip()
        return Response(speech=speech, cards=cards, route="quiz",
                        raw=f"{prefix}\n\n{_question_card(item, scope)}")

    def _explain_quiz(self, t: Turnlog) -> Response:
        """Explain the last answer. **The only place in the quiz that may call a model.**

        Two stages, and the staging is the whole point. `explain_locally` returns whatever the
        DECK knows — the worked solution the practice paper shipped with, the option he did not
        pick, the terms his answer missed. That costs nothing and is often better than a model,
        because it is the actual answer from the actual paper.

        Only when the deck has nothing more to say is `agents/quiz_agent` reached, and that is
        precisely the case LB carved out: *unless I ask for a further explanation*.
        """
        from tools.quiz_grade import explain_locally

        session = self.quiz
        # `last_item` before `item`, because by the time he says "explain that" the NEXT
        # question is already on the table. Explaining that one would hand him the answer to a
        # question he has not been given a chance to attempt — the quiz spoiling itself.
        item = session.last_item or session.item
        if item is None:
            t.extras.append("quiz: nothing to explain")
            return Response(speech="I have not asked you anything yet, so there is nothing to "
                                   "explain. Give me an answer first.",
                            route="quiz", raw="Nothing to explain yet.")

        question = getattr(item, "question", "")
        answer = getattr(item, "answer", "")

        local = explain_locally(item, session.last_grade)
        if local:
            t.extras.append("quiz: explained from the deck, no API call")
            return Response(
                speech=local,
                cards=[Card(CardKind.MARKDOWN, "Explanation", local)],
                route="quiz", raw=local)

        # The deck has the answer and nothing behind it. This is the one call.
        from agents.quiz_agent import explain_quiz_answer

        t.extras.append("quiz: explained by the agent (1 API call)")
        t0 = time.monotonic()
        explanation = explain_quiz_answer(question=question, correct_answer=answer,
                                          user_answer=session.last_answer)
        t.agent_s = time.monotonic() - t0

        spoken = split(explanation, route="quiz",
                       fallback="I've put the explanation on the screen.")
        return Response(speech=spoken.speech, cards=list(spoken.cards), route="quiz",
                        raw=explanation)

    def _leave_quiz_reply(self, t: Turnlog) -> Response:
        """Exit, with the score.

        A quiz that does not tell you how you did is a quiz you cannot use to decide what to
        revise next, which is the only reason to sit one.
        """
        tally = self.quiz.tally() if self.quiz else ""
        subject = self.quiz.subject if self.quiz else ""
        self.mode = "normal"
        self.quiz = None
        t.extras.append("left quiz")

        if not tally:
            return Response(speech="Alright, quiz over. Back to normal.", route="quiz",
                            raw="Exiting quiz mode.")
        where = f" on {subject}" if subject else ""
        line = f"Quiz over. You got {tally}{where}."
        return Response(speech=f"{line} Back to normal.", route="quiz", raw=line)

    def leave_quiz(self) -> None:
        """Break the lock from outside — the escape hatch.

        A mode you cannot see is a mode you get stuck in, and a mode whose only exit is a
        transcript is one `tiny.en` can trap you in. This is the way out that does not depend
        on being heard correctly.
        """
        self.mode = "normal"
        self.quiz = None
