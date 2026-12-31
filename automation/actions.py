"""Interactions avec les pages et vérification des actions."""
from __future__ import annotations

import asyncio
import os
import random
import re
import time
from urllib.parse import urlparse

from .. import automation as runtime
from .links import _matches_domain, web_host
from .profiles import check_instagram_page

_INSTAGRAM_DELAYS = {"like": (2, 4), "follow": (3, 5), "comment": (5, 10), "story": (5, 10)}


def _instagram_action_time(action: str) -> float | None:
    """Fixer l'instant minimal de l'action juste avant la navigation."""
    bounds = _INSTAGRAM_DELAYS.get(action)
    return time.monotonic() + random.uniform(*bounds) if bounds else None


async def _wait_for_action(action_at: float, check_access) -> None:
    while (remaining := action_at - time.monotonic()) > 0:
        if check_access:
            check_access()
        await asyncio.sleep(min(remaining, 0.5) if check_access else remaining)


async def _profile_button(page, labels: list, username: str) -> tuple:
    """Bouton du profil ciblé : visible, libellé exact, au-dessus des suggestions.

    La section « Suggested for you » peut se charger dans le même conteneur
    après le clic : la position relative au pseudo et à ce titre fait foi.
    """
    try:
        found = await page.evaluate("""([username, labels]) => {
            const norm = text => (text || '').replace(/\\s+/g, ' ').trim();
            const wanted = norm(username).toLowerCase().replace(/^@/, '');
            const visible = el => {
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return rect.width > 0 && rect.height > 0
                    && style.display !== 'none' && style.visibility !== 'hidden';
            };
            const headings = [...document.querySelectorAll('h1, h2, span, a')]
                .filter(el => visible(el)
                    && norm(el.textContent).toLowerCase().replace(/^@/, '') === wanted)
                .sort((a, b) => {
                    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
                    return ra.width * ra.height - rb.width * rb.height;
                });
            if (!headings.length) return null;
            const headingRect = headings[0].getBoundingClientRect();
            let suggestedTop = Infinity;
            for (const el of document.querySelectorAll('*')) {
                if (el.children.length === 0 && visible(el)
                        && ['suggested for you', 'suggestions pour vous']
                            .includes(norm(el.textContent).toLowerCase())) {
                    suggestedTop = Math.min(suggestedTop, el.getBoundingClientRect().top);
                }
            }
            const buttons = [...document.querySelectorAll('button, [role="button"]')];
            for (let i = 0; i < buttons.length; i++) {
                const el = buttons[i];
                if (!visible(el)) continue;
                const rect = el.getBoundingClientRect();
                if (rect.top >= suggestedTop || rect.bottom <= headingRect.top) continue;
                const text = (norm(el.innerText || el.textContent) || norm(el.getAttribute('aria-label'))).toLowerCase();
                const label = labels.find(item => norm(item).toLowerCase() === text);
                if (label) return [label, i];
            }
            return null;
        }""", [username, labels])
    except Exception:
        return None, None
    if not found:
        return None, None
    label, index = found
    return page.locator('button, [role="button"]').nth(index), label


async def _action_button(page, labels: list, *, profile_username: str | None = None) -> tuple:
    """Un seul bouton principal, hors listes de commentaires et suggestions."""
    if profile_username is not None:
        return await _profile_button(page, labels, profile_username)
    scope = page
    match = (None, None)
    for label in labels:
        buttons = scope.get_by_role("button", name=str(label), exact=True)
        for i in range(await buttons.count()):
            candidate = buttons.nth(i)
            if not await candidate.is_visible():
                continue
            if not await candidate.evaluate("""el => {
                if (el.closest('li, [role="listitem"], aside, [data-testid*="comment" i], [aria-label*="comment" i]'))
                    return false;
                const {width, height} = (el.querySelector('svg') || el).getBoundingClientRect();
                return width * height >= 300;
            }"""):
                continue
            if match[0] is not None:
                raise RuntimeError("Plusieurs boutons possibles : vérifie la page manuellement.")
            match = (candidate, label)
    return match


async def _wait_profile_button(page, labels: list, username: str) -> None:
    """Attend le bouton du profil (SPA : rendu après le chargement initial)."""
    try:
        await page.wait_for_function("""([username, labels]) => {
            const norm = text => (text || '').replace(/\\s+/g, ' ').trim();
            const wanted = norm(username).toLowerCase().replace(/^@/, '');
            const visible = el => {
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return rect.width > 0 && rect.height > 0
                    && style.display !== 'none' && style.visibility !== 'hidden';
            };
            const headings = [...document.querySelectorAll('h1, h2, span, a')]
                .filter(el => visible(el)
                    && norm(el.textContent).toLowerCase().replace(/^@/, '') === wanted)
                .sort((a, b) => {
                    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
                    return ra.width * ra.height - rb.width * rb.height;
                });
            if (!headings.length) return false;
            const headingRect = headings[0].getBoundingClientRect();
            let suggestedTop = Infinity;
            for (const el of document.querySelectorAll('*')) {
                if (el.children.length === 0 && visible(el)
                        && ['suggested for you', 'suggestions pour vous']
                            .includes(norm(el.textContent).toLowerCase())) {
                    suggestedTop = Math.min(suggestedTop, el.getBoundingClientRect().top);
                }
            }
            return [...document.querySelectorAll('button, [role="button"]')].some(el => {
                if (!visible(el)) return false;
                const rect = el.getBoundingClientRect();
                if (rect.top >= suggestedTop || rect.bottom <= headingRect.top) return false;
                const text = norm(el.innerText || el.textContent) || norm(el.getAttribute('aria-label'));
                return labels.some(item => norm(item).toLowerCase() === text.toLowerCase());
            });
        }""", arg=[username, labels], polling=200, timeout=10000)
    except Exception:
        pass


async def _wait_action_button(page, labels: list) -> None:
    """Attend un bouton d'action visible hors commentaires (SPA Instagram)."""
    try:
        await page.wait_for_function("""(labels) => {
            const norm = text => (text || '').replace(/\\s+/g, ' ').trim();
            const visible = el => {
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return rect.width > 0 && rect.height > 0
                    && style.display !== 'none' && style.visibility !== 'hidden';
            };
            return [...document.querySelectorAll('button, [role="button"]')].some(el => {
                if (!visible(el)) return false;
                if (el.closest('li, [role="listitem"], aside, [data-testid*="comment" i], [aria-label*="comment" i]'))
                    return false;
                const box = (el.querySelector('svg') || el).getBoundingClientRect();
                if (box.width * box.height < 300) return false;
                return labels.some(item => norm(item).toLowerCase()
                    === norm(el.innerText || el.textContent).toLowerCase());
            });
        }""", arg=labels, polling=200, timeout=10000)
    except Exception:
        pass


class MissingActionButton(RuntimeError):
    """Aucun bouton principal identifiable avant le clic."""


class UnconfirmedClick(RuntimeError):
    """Le clic a été effectué mais l'état attendu ne s'est pas confirmé."""


async def _run_step(page, step: dict) -> str | None:
    result = None
    if "wait" in step:
        await page.wait_for_timeout(int(step["wait"]) * 1000)
    if "goto" in step:
        await page.goto(step["goto"], wait_until="domcontentloaded", timeout=60000)
    if "click_text" in step:
        await page.get_by_text(str(step["click_text"]), exact=False).first.click(timeout=15000)
    if "click_any_text" in step:
        expects = step.get("expect_any_text") or []
        labels = step["click_any_text"]
        profile_username = None
        if "Follow" in labels and _matches_domain(web_host(page.url, secure=True), "instagram.com"):
            profile_username = urlparse(page.url).path.strip("/")
        if profile_username is not None:
            await runtime._wait_profile_button(page, labels + expects, profile_username)
        else:
            await runtime._wait_action_button(page, labels + expects)
        button, label = await runtime._action_button(page, labels + expects, profile_username=profile_username)
        if button is None:
            raise MissingActionButton(f"Aucun bouton principal trouvé pour {labels[0]}.")
        if label in expects:
            result = label
        else:
            await button.click(timeout=15000)
            if expects:
                for _ in range(60):
                    _, result = await runtime._action_button(page, labels + expects, profile_username=profile_username)
                    if result in expects:
                        break
                    await page.wait_for_timeout(500)
                else:
                    raise UnconfirmedClick(f"Clic {label} effectué, résultat non confirmé.")
    if "click_selector" in step:
        await page.locator(str(step["click_selector"])).first.click(timeout=15000)
    if "fill_selector" in step:
        value = step.get("text", "") or os.getenv(step.get("text_env", ""), "")
        await page.locator(str(step["fill_selector"])).first.fill(str(value), timeout=15000)
    if "wait_for_selector" in step:
        await page.locator(str(step["wait_for_selector"])).first.wait_for(
            state="visible", timeout=15000
        )
    if "scroll_down" in step:
        await page.evaluate(f"window.scrollBy(0, {int(step['scroll_down'])})")
    return result


def _instagram_story_username(url: str) -> str | None:
    match = re.fullmatch(r"/stories/([A-Za-z0-9_.]+)(?:/[^/]+)?/?", urlparse(url).path)
    return match.group(1).lower() if match else None


async def _view_all_stories(page, cfg: dict, *, action_at: float | None = None, check_access=None) -> None:
    """Avance dans les stories (flèche droite) jusqu'à la fermeture du viewer."""
    deadline = time.monotonic() + float(cfg.get("story_view_timeout_seconds", 120))
    viewer = page.locator('[role="dialog"]')
    appeared = False
    while time.monotonic() < deadline:
        if check_access:
            check_access()
        visible = await viewer.count() > 0 and await viewer.first.is_visible()
        if visible:
            appeared = True
            if action_at is not None:
                # La lecture automatique peut fermer le lecteur pendant l'attente.
                remaining = action_at - time.monotonic()
                if remaining > 0:
                    await asyncio.sleep(min(remaining, 0.5))
                    continue
                await check_instagram_page(page)
            await page.keyboard.press("ArrowRight")
            if action_at is not None:
                action_at = _instagram_action_time("story")
        elif appeared:
            return
        await asyncio.sleep(0.5 if action_at is not None else 1)
    raise UnconfirmedClick("Stories non confirmées : le viewer ne s'est pas terminé.")
