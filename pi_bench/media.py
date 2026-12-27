"""Direct controls for the official YouTube site and Spotify player."""

import re
from contextlib import suppress

from opennest.browser import browser_timeout
from playwright.async_api import Error
from playwright.async_api import TimeoutError as BrowserTimeout

from pi_bench.browser_routes import search_url


async def control_media(page, action):
    playback = await page.evaluate("""async action => {
        const media = [...document.querySelectorAll('video, audio')].filter(el =>
            (el.currentSrc || el.srcObject) && (el.tagName === 'AUDIO' ||
            (el.getClientRects().length && getComputedStyle(el).visibility === 'visible')));
        const score = el => (el.paused ? 0 : 1_000_000_000) +
            (el.tagName === 'AUDIO' ? 1 : el.clientWidth * el.clientHeight);
        const element = media.sort((a, b) => score(b) - score(a))[0];
        if (!element) return null;
        if (action === 'pause') {
            element.pause();
        } else {
            let timer;
            try {
                await Promise.race([element.play(), new Promise((_, reject) => {
                    timer = setTimeout(() => reject(new Error('Playback did not start.')), 4000);
                })]);
            } catch (error) {
                element.pause();
                return {error: error.message};
            } finally {
                clearTimeout(timer);
            }
        }
        return {paused: element.paused, currentTime: element.currentTime};
    }""", action)
    if playback is not None:
        if "error" in playback:
            raise ValueError(playback["error"])
        return playback

    # The Spotify embed may keep its audio node outside the document. Read the
    # accessible toggle state before and after a real click, including on retries.
    toggle = page.locator('[data-testid="play-pause-button"], [data-testid="control-button-playpause"]').first
    if not await toggle.count():
        raise ValueError("No media is loaded on this page.")
    want_pause = action == "pause"
    label = (await toggle.get_attribute("aria-label", timeout=700) or "").casefold()
    if "pause" not in label and "play" not in label and "resume" not in label:
        raise ValueError("The player is not ready yet.")
    if ("pause" in label) == want_pause:
        close = page.locator(
            '[role="dialog"] button[aria-label="Close" i]:visible, '
            '[role="dialog"] button[aria-label="Dismiss" i]:visible'
        ).first
        if await close.count():
            with suppress(Error):
                await close.click(timeout=750)
        await toggle.click(timeout=2000)
        try:
            await page.wait_for_function("""paused => {
                const button = document.querySelector('[data-testid="play-pause-button"], [data-testid="control-button-playpause"]');
                const label = button?.getAttribute("aria-label") || "";
                return paused ? /play|resume/i.test(label) : /pause/i.test(label);
            }""", arg=want_pause, timeout=2000)
        except BrowserTimeout:
            raise ValueError("The player didn't confirm playback.") from None
    return {"paused": want_pause, "currentTime": 0}


async def pause_if_playing(page):
    """Leave a loaded player at its current position before starting another."""
    await page.evaluate("""() => {
        const media = [...document.querySelectorAll("video, audio")].filter(el => !el.paused);
        if (media.length) {
            media.forEach(el => el.pause());
            return;
        }
        const playing = document.querySelector(
            '[data-testid="play-pause-button"][aria-label*="pause" i], ' +
            '[data-testid="control-button-playpause"][aria-label*="pause" i]');
        if (playing) playing.click();
    }""")


async def play_spotify(page, query):
    url = search_url("spotify", query)
    if page.url != url:
        await page.goto(url, wait_until="domcontentloaded", timeout=browser_timeout(7000))
    try:
        link = page.locator('a[href*="/track/"]:visible').first
        await link.wait_for(timeout=browser_timeout(4000))
        track = await page.evaluate(r"""() => {
            for (const link of document.querySelectorAll('a[href*="/track/"]')) {
                const match = (link.getAttribute('href') || '').match(/\/track\/([A-Za-z0-9]{15,30})/);
                const title = (link.innerText || link.textContent || '').trim();
                if (!match || !title || !link.getClientRects().length) continue;
                const row = link.closest('[data-testid="tracklist-row"], [data-testid="top-result-card"]') || link.parentElement;
                const artist = row?.querySelector('a[href*="/artist/"]')?.innerText.trim() || '';
                return {id: match[1], title, artist};
            }
            return null;
        }""")
    except Error:
        track = None
    if not track or not re.fullmatch(r"[A-Za-z0-9]{15,30}", track.get("id", "")):
        return {"found": False, "spotify_url": url, "playing": False}

    track_id = track["id"]
    await page.goto(f"https://open.spotify.com/embed/track/{track_id}", wait_until="domcontentloaded",
                    timeout=browser_timeout(6000))
    playing = False
    try:
        button = page.locator(
            '[data-testid="play-pause-button"]:not([disabled]):not([aria-disabled="true"]), '
            'button[aria-label="Play"]:not([disabled]):not([aria-disabled="true"])'
        ).first
        await button.wait_for(state="visible", timeout=browser_timeout(3500))
        if "pause" not in (await button.get_attribute("aria-label", timeout=500) or "").casefold():
            await button.click(timeout=2000)
        await page.wait_for_function("""() => Boolean(document.querySelector(
            '[data-testid="play-pause-button"][aria-label*="Pause" i], button[aria-label="Pause"]'
        )) || [...document.querySelectorAll('audio, video')].some(el => !el.paused)""", timeout=2000)
        playing = True
    except Error:
        pass
    return {
        "found": True, "title": track["title"], "artist": track["artist"],
        "spotify_url": f"https://open.spotify.com/track/{track_id}",
        "playing": playing, "preview": True,
    }


async def play_youtube(page, query=None):
    """Choose the first regular video result, never a sponsored card or a Short."""
    if query is not None:
        url = search_url("youtube", query)
        if page.url != url:
            await page.goto(url, wait_until="domcontentloaded", timeout=browser_timeout(8000))
    link = page.locator(
        'ytd-video-renderer a#video-title[href^="/watch?"]:visible, '
        'ytm-video-with-context-renderer a[href^="/watch?"]:visible'
    ).first
    try:
        await link.wait_for(timeout=browser_timeout(4500))
        title = (await link.inner_text(timeout=700)).strip() or await link.get_attribute("title", timeout=700)
        await link.click(timeout=2500)
    except BrowserTimeout:
        return {"found": False, "playing": False}
    result = {"found": True, "title": title or "video", "playing": False}
    try:
        await page.wait_for_function("""() => location.pathname === '/watch' &&
            [...document.querySelectorAll('video')].some(el => el.currentSrc && el.getClientRects().length)
        """, timeout=browser_timeout(5000))
        result.update(await control_media(page, "play"))
        result["playing"] = not result["paused"]
    except (ValueError, Error):
        pass
    return result
