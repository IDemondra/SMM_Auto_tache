"""Exécution des tâches, délais et création des preuves JPEG."""
from __future__ import annotations

import asyncio
import os
import random
import re
import time
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlparse

from .. import automation as runtime
from .. import comments
from .actions import (
    MissingActionButton,
    UnconfirmedClick,
    _instagram_action_time,
    _instagram_story_username,
    _view_story,
    _wait_for_action,
)
from .chromium import _mobile_mode
from .links import _FOLLOWED, _REQUESTED, URL_RE, _matches_domain, classify, parse_instruction, web_host
from .login import _submit_login
from .network import task_network
from .profiles import (
    InstagramSessionChallenge, check_instagram_page, login_profile_for, profile_key, screenshot_prefix,
    verified_profile_label,
)

_INSTAGRAM_UNAVAILABLE = re.compile(
    r"^(?:(?:Sorry,? )?(?:This )?(?:page|post|content|profile|reel) "
    r"(?:isn['’]t available|is unavailable|is no longer available)"
    r"|(?:Désolé,? )?(?:Cette (?:page|publication)|Ce (?:contenu|profil|reel)) "
    r"(?:n['’]est (?:malheureusement )?(?:pas|plus) disponible|est indisponible))[.!]?", re.I)
_STORY_UNAVAILABLE = re.compile(
    r"^(?:(?:This )?story (?:isn['’]t available|is (?:no longer available|unavailable)|has expired)"
    r"|(?:Cette )?story (?:n['’]est (?:pas|plus) disponible|est indisponible|a expiré))[.!]?$", re.I)


def _instagram_target(url: str, action: str) -> str | None:
    if action in ("like", "comment"):
        return comments.post_id(url)
    if action == "follow":
        username = urlparse(url).path.strip("/")
        if re.fullmatch(r"[A-Za-z0-9_.]{1,30}", username):
            return username.lower()
    return None


async def _unavailable_reason(page, action: str, target: str | None, story: str | None,
                              *, status: int = 0, check_text: bool = True) -> str:
    if not (target or story):
        return ""
    label = "Story" if story else "Profil" if action == "follow" else "Publication"
    if status in (404, 410):
        return f"{label} Instagram indisponible (HTTP {status})."
    if not _matches_domain(web_host(page.url, secure=True), "instagram.com"):
        return "Instagram a redirigé vers un autre site."
    if check_text:
        if await page.get_by_role("heading", name=_INSTAGRAM_UNAVAILABLE).first.is_visible():
            return "Instagram indique que cette page est indisponible."
        if story and await page.get_by_text(_STORY_UNAVAILABLE).first.is_visible():
            return "Cette Story est indisponible ou a expiré."
    if story:
        if _instagram_story_username(page.url) != story:
            return "Instagram a redirigé vers une autre page avant l’ouverture de la Story."
    else:
        # Le volet mobile /comments/ appartient toujours à la publication d’origine.
        current = comments.post_id(page.url, allow_comments=True) if action == "comment" else _instagram_target(page.url, action)
        if current != target:
            return "Instagram a redirigé vers une autre page."
    return ""


_FOLLOW_LABELS = ["Follow", "Suivre", *_FOLLOWED, *_REQUESTED]


async def _verify_follow_proof(page, task: dict, cfg: dict, prof: dict) -> bool:
    target = _instagram_target(task["url"], "follow")
    if target:
        button, label = await runtime._action_button(page, _FOLLOW_LABELS, profile_username=target)
        if (button is not None and label in _FOLLOWED and _instagram_target(page.url, "follow") == target
                and login_profile_for(page.url, cfg, account=task.get("account")) is prof):
            return True
    task["skip_reason"] = "Abonnement non confirmé sur le profil demandé."
    task["failure_kind"] = "uncertain"
    return False


async def execute_task(task: dict, *, cfg: dict, base: Path, screenshots: Path,
                       proxy: str | None = None, route_handler=None, comment_db: Path | None = None,
                       browser: runtime.TaskBrowser | None = None) -> None:
    """Exécute une tâche dans le navigateur. Un gestionnaire de routes impose une visite anonyme."""
    visit_only = route_handler is not None
    account = task.get("account")
    prof = None if visit_only else login_profile_for(task["url"], cfg, account=account)
    instagram = prof and _matches_domain(prof.get("domain", ""), "instagram.com")
    if instagram and prof.get("session_verified") is False:
        raise RuntimeError("Compte Instagram en pause. Reconnecte-le avant de reprendre.")
    comment_text = task.get("comment_text")
    if comment_text is not None and (comment_db is None or prof is None or not comments.post_id(task["url"])):
        raise RuntimeError("Aucun profil Instagram disponible pour cette publication.")
    series = (browser is not None and not proxy and not visit_only
              and _matches_domain(web_host(task["url"], secure=True), "instagram.com"))
    if series and (not prof or profile_key(prof) != account or account not in browser._users):
        raise RuntimeError("Le compte Instagram demandé ne correspond pas à un profil de la série.")
    action = str(task.get("instruction") or "").strip().lower()
    # Un scénario personnalisé peut avoir déjà effectué une autre action.
    can_skip = not visit_only and (series or action in ("like", "comment", "story")) and not (task.get("scenario") or {}).get("steps")
    target = _instagram_target(task["url"], action) if can_skip else None
    story = None
    if not visit_only and not task.get("instruction_steps") and not (task.get("scenario") or {}).get("steps"):
        story = _instagram_story_username(task["url"])
    verify_follow = task.get("verify_follow", False)
    verify_only = task.get("verify_only", False)
    visit_only_like = action == "like" and task.get("visit_only_like", False)
    read_only = visit_only or verify_only or visit_only_like
    recovering = verify_only or task.get("reopened", False) or task.get("check_identity", False)
    allow_login = not (read_only or verify_follow or recovering or comment_text is not None)
    if verify_only and (not target or action not in ("like", "comment")
                        or (action == "comment" and not comment_text)):
        raise RuntimeError("La tâche interrompue ne peut pas être vérifiée sans nouvelle action.")
    if verify_follow and (action != "follow" or not target):
        raise RuntimeError("Impossible de rattacher la preuve à un profil Instagram.")
    keep = bool(series and prof.get("user_data_dir"))
    browser = browser or runtime.TaskBrowser({})
    try:
        async with (
            browser.page_for(prof, cfg, base, proxy, route_handler, keep=keep) as page,
            task_network(page, cfg, task, keep=keep) if instagram else nullcontext(),
        ):
            completed = False
            capture_allowed = not instagram
            navigated = False
            try:
                login = cfg.get("login", {}) if allow_login else {}
                host = web_host(task["url"], secure=True)
                if login.get("enabled") and host and host == web_host(login["url"], secure=True):
                    user, password = os.getenv("SITE_USERNAME", ""), os.getenv("SITE_PASSWORD", "")
                    if not (user and password):
                        raise RuntimeError("Identifiants site absents du fichier data/.env (SITE_USERNAME/SITE_PASSWORD)")
                    await page.goto(login["url"], wait_until="domcontentloaded", timeout=60000)
                    await _submit_login(page, login, user, password)
                    await page.wait_for_timeout(2000)
                action_at = _instagram_action_time(action) if instagram and not (verify_follow or verify_only) else None
                if story:
                    task["action_started"] = True
                response = await page.goto(task["url"], wait_until="domcontentloaded", timeout=60000)
                navigated = True
                status = response.status if response else 0
                if instagram and _matches_domain(web_host(page.url, secure=True), "instagram.com"):
                    await check_instagram_page(page)
                reason = await _unavailable_reason(page, action, target, story, status=status, check_text=False)
                if reason:
                    task["target_unavailable"] = True
                    task["skip_reason"] = reason
                    return
                if status >= 400:
                    raise RuntimeError(f"Page inaccessible (HTTP {status}).")
                check_access = task.get("check_access")
                wait_s = task.get("wait_seconds")
                use_visit_wait = not story and action_at is None and not (keep and (task.get("instruction_steps") or comment_text))
                if wait_s is not None or use_visit_wait:
                    await page.wait_for_timeout(
                        int(wait_s if wait_s is not None else cfg.get("visit_wait_seconds", 2)) * 1000
                    )
                if prof:
                    if login_profile_for(page.url, cfg, account=account) is not prof:
                        raise RuntimeError("Redirection vers un domaine inattendu.")
                    if allow_login and (not keep or prof.get("username_selector")):
                        require = bool(task.get("auth_requested") or task.get("instruction_steps"))
                        task["auth_done"] = await runtime._do_auth(page, prof, task["url"], require=require)
                        if login_profile_for(page.url, cfg, account=account) is not prof:
                            if story or action in ("like", "comment"):
                                task["target_unavailable"] = True
                                label = "Story" if story else "publication"
                                task["skip_reason"] = f"Instagram a redirigé vers un autre site : {label} indisponible."
                                return
                            raise RuntimeError("Redirection vers un domaine inattendu après connexion.")
                        if instagram:
                            await check_instagram_page(page)
                    if action_at is not None:
                        await _wait_for_action(action_at, check_access)
                    task["session_cookies"] = await runtime._session_cookie_names(page, prof)
                needs_session = (keep or visit_only_like or verify_follow or recovering
                                 or task.get("auth_requested") or comment_text is not None)
                if needs_session and not task.get("session_cookies"):
                    raise RuntimeError("Connexion non confirmée : vérifie la session du réseau.")
                viewer = ""
                if recovering:
                    expected = browser._observed.get(account) or verified_profile_label(prof)
                    viewer = await browser.check_user(prof, require_username=True)
                    if not viewer or (prof.get("distributor_label") and
                                      (not expected or viewer.casefold() != expected.casefold())):
                        raise RuntimeError("Impossible de confirmer le profil après l’interruption.")
                elif keep or verify_follow or (series and (story or comment_text is not None)):
                    viewer = await browser.check_user(prof)
                if instagram:
                    await check_instagram_page(page)
                reason = await _unavailable_reason(page, action, target, story)
                if reason:
                    task["target_unavailable"] = True
                    task["skip_reason"] = reason
                    return
                if check_access:
                    check_access()
                if not read_only:
                    await runtime._dismiss_interstitial(page)
                if verify_only and action == "like":
                    step = parse_instruction("like")[1][0]
                    expected = step["expect_any_text"]
                    labels = step["click_any_text"] + expected
                    await runtime._wait_action_button(page, labels)
                    button, label = await runtime._action_button(page, labels)
                    if button is None or label not in expected or _instagram_target(page.url, action) != target:
                        raise UnconfirmedClick("Like non confirmé. Aucun nouveau clic.")
                    task["verified"] = True
                elif verify_follow:
                    # Attendre le bouton sans rejouer le clic. La capture vérifie l’abonnement.
                    await runtime._wait_profile_button(page, _FOLLOW_LABELS, target)
                elif comment_text is not None:
                    task["action_started"] = True
                    await comments.publish(
                        page, task["url"], comment_text, db=comment_db,
                        profile=profile_key(prof), allowed=task["comment_allowed"],
                        username=viewer, mobile=_mobile_mode(cfg), verify_only=verify_only,
                        resolve_username=(lambda: browser.check_user(prof, require_username=True)) if series else None,
                    )
                    task["comment_confirmed"] = True
                    if verify_only:
                        task["verified"] = True
                elif story:
                    await _view_story(page, story, check_access, viewer=viewer)
                elif visit_only_like:
                    await runtime._run_step(page, {"scroll_down": 800})
                elif not visit_only:
                    for txt in cfg.get("generic_click_texts", []):
                        if instagram:
                            await check_instagram_page(page)
                        if check_access:
                            check_access()
                        try:
                            loc = page.get_by_text(str(txt), exact=False).first
                            if await loc.count() > 0:
                                task["action_started"] = True
                                await loc.click(timeout=5000)
                        except Exception as e:  # un clic générique ne doit pas faire échouer la visite
                            runtime.log.warning("Clic générique ignoré (%s)", type(e).__name__)
                    steps = task.get("instruction_steps", []) + (task.get("scenario") or {}).get("steps", [])
                    for step in steps:
                        if instagram:
                            await check_instagram_page(page)
                        if check_access:
                            check_access()
                        task["action_started"] = True
                        result = await runtime._run_step(page, step)
                        if result in _REQUESTED:
                            task["requested"] = True
                if instagram:
                    await check_instagram_page(page)
                    if keep or recovering:
                        await browser.check_user(prof)
                if target and action != "follow":
                    reason = await _unavailable_reason(page, action, target, story)
                    if reason:
                        task["target_unavailable"] = True
                        task["skip_reason"] = reason
                        return
                completed = True
                if instagram and (story or task.get("comment_confirmed")
                                  or (action == "like" and target and not visit_only_like)):
                    task["action_confirmed"] = True
            except InstagramSessionChallenge:
                raise
            except Exception as error:
                if instagram:
                    # Une boîte de vérification peut masquer le bouton ou interrompre le clic.
                    await check_instagram_page(page)
                    if navigated and (story or comment_text is not None):
                        reason = await _unavailable_reason(page, action, target, story)
                        if reason:
                            task["target_unavailable"] = True
                            task["skip_reason"] = reason
                            return
                    capture_allowed = True
                if not can_skip or not isinstance(error, (MissingActionButton, UnconfirmedClick,
                                                         comments.CommentUnavailable, comments.CommentUnconfirmed)):
                    raise
                task["skip_reason"] = str(error)
                task["failure_kind"] = "button" if isinstance(error, (MissingActionButton, comments.CommentUnavailable)) else "uncertain"
            finally:
                # En série, seul le Follow exige une preuve de réussite.
                # Ne jamais transmettre une page de sécurité ou de connexion Instagram.
                capture = not verify_only and (completed or capture_allowed) and not task.get("skip_reason") and (
                    not completed or (series and action == "follow")
                    or (not series and action != "like" and cfg.get("screenshot_on_success", True)))
                if page is not None and action != "comment" and comment_text is None and capture:
                    try:
                        # Instagram peut annuler l’abonnement pendant la capture, y compris à la reprise.
                        proof = completed and series and action == "follow" and not task.get("requested")
                        if not proof or await _verify_follow_proof(page, task, cfg, prof):
                            screenshots.mkdir(exist_ok=True)
                            prefix = screenshot_prefix(prof) if instagram else ""
                            shot = screenshots / f"{prefix}{int(time.time())}_{os.urandom(8).hex()}.jpg"
                            mobile_proof = completed and instagram and action == "follow" and _mobile_mode(cfg)
                            options = {"quality": 50, "scale": "css"} if mobile_proof else {"quality": 75}
                            await page.screenshot(path=str(shot), type="jpeg", timeout=5000, **options)
                            if proof and not await _verify_follow_proof(page, task, cfg, prof):
                                shot.unlink(missing_ok=True)
                            else:
                                task["screenshot"] = str(shot)
                    except Exception as e:
                        runtime.log.warning("Capture impossible (%s)", type(e).__name__)
                if completed and not keep and not read_only:
                    try:  # passage humain : un scroll aléatoire avant de quitter la page
                        fraction = random.uniform(0.4, 1.0)
                        await page.evaluate(
                            f"window.scrollTo(0, document.documentElement.scrollHeight * {fraction:.3f})")
                        await page.wait_for_timeout(random.randint(300, 800))
                    except Exception as e:
                        runtime.log.warning("Scroll final ignoré (%s)", type(e).__name__)
    except ImportError as e:
        raise RuntimeError(
            "Playwright introuvable. Suis la procédure d’installation pour ton appareil dans le guide."
        ) from e


def action_label(task: dict) -> str:
    """Action réellement demandée par l'utilisateur (pas le type de lien)."""
    instr = (task.get("instruction") or "").lower()
    if instr == "story":
        return "📖 Story"
    if instr == "comment":
        return "💬 Commentaire"
    if "follow" in instr or "suivre" in instr:
        return "➕ Follow"
    if "like" in instr or "j'aime" in instr:
        return "❤️ Like"
    if task.get("auth_requested"):
        return "🔐 Connecté + visite"
    if task.get("instruction_steps"):
        return "🎯 Action personnalisée"
    return "👁 Visite"


def failure_reason(error: Exception) -> str:
    if isinstance(error, asyncio.TimeoutError) or type(error).__name__ == "TimeoutError":
        return "Délai dépassé. Le résultat de cette tâche est incertain."
    if isinstance(error, InstagramSessionChallenge):
        return str(error)[:400]
    if isinstance(error, RuntimeError) and str(error):
        return str(error)[:400]
    return f"Action interrompue ({type(error).__name__}). Le résultat est incertain."


def task_timeout(cfg: dict) -> float:
    return float(cfg.get("task_timeout_seconds", 180))


async def wait_between_tasks(last_finished: float | None, cfg: dict) -> None:
    if last_finished is None:
        return
    maximum = min(120.0, max(0.0, float(cfg.get("inter_task_delay_max_seconds", 0))))
    if maximum == 0:
        return
    remaining = random.uniform(0, maximum) - (time.monotonic() - last_finished)
    if remaining > 0:
        runtime.log.info("Pause de %.0f s avant la prochaine tâche", remaining)
        await asyncio.sleep(remaining)


def make_task(url: str, instruction: str = "", *, cfg: dict, account=None) -> dict:
    kind, scenario = classify(url, cfg)
    instruction = URL_RE.sub("", instruction).strip()
    wait_s, steps = parse_instruction(instruction)
    return {
        "url": url, "kind": kind, "scenario": scenario,
        "instruction": instruction, "wait_seconds": wait_s, "instruction_steps": steps,
        "auth_requested": bool(re.search(r"auth|connect|login", instruction or "", re.I)),
        "auth_done": False, "account": account,
    }
