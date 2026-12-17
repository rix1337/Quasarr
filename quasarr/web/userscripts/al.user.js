// ==UserScript==
// @name         AL Quasarr Helper
// @namespace    http://tampermonkey.net/
// @version      1.0
// @description  Resolve the AL release page, solve its image CAPTCHA, decrypt links, and transfer them to Quasarr
// @match        *://{al}/*
// @match        *://www.{al}/*
// @require      https://cdnjs.cloudflare.com/ajax/libs/crypto-js/4.2.0/crypto-js.min.js
// @grant        none
// @run-at       document-idle
// ==/UserScript==

(function () {
  "use strict";

  const STORAGE_KEY = "quasarr-al-transfer";
  const query = new URLSearchParams(window.location.search);

  if (query.get("transfer_url") && query.get("pkg_id")) {
    sessionStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        transferUrl: query.get("transfer_url"),
        packageId: query.get("pkg_id"),
        title: query.get("pkg_title") || "",
        password: query.get("pkg_pass") || "",
        releaseId: query.get("quasarr_release_id") || "",
        episode: query.get("quasarr_episode") || "",
      })
    );
  }

  let transfer = null;
  try {
    transfer = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || "null");
  } catch (_error) {
    transfer = null;
  }
  if (!transfer || !transfer.transferUrl || !transfer.packageId) return;

  const clean = (value) => String(value || "").trim();
  const releaseId = (() => {
    const fromQuery = Number.parseInt(clean(transfer.releaseId), 10);
    if (Number.isFinite(fromQuery) && fromQuery > 0) return fromQuery;
    const fromPassword = clean(transfer.password);
    if (/^\d+$/.test(fromPassword)) return Number.parseInt(fromPassword, 10);
    return 1;
  })();

  const episode = (() => {
    const fromQuery = Number.parseInt(clean(transfer.episode), 10);
    if (Number.isFinite(fromQuery) && fromQuery > 0) return fromQuery;
    const match = clean(transfer.title).match(/\bS\d{1,4}E(\d+)\b/i);
    if (match) return Number.parseInt(match[1], 10);
    if (!/\bS\d{1,4}\b/i.test(clean(transfer.title))) {
      const alt = clean(transfer.title).match(/\.E(\d+)\b/i);
      if (alt) return Number.parseInt(alt[1], 10);
    }
    return null;
  })();

  const panel = document.createElement("div");
  panel.setAttribute("aria-live", "polite");
  Object.assign(panel.style, {
    position: "fixed",
    top: "16px",
    right: "16px",
    zIndex: "2147483647",
    width: "min(420px, calc(100vw - 32px))",
    padding: "16px",
    borderRadius: "12px",
    background: "#111",
    color: "#fff",
    boxShadow: "0 12px 40px rgba(0, 0, 0, 0.45)",
    fontFamily: "system-ui, sans-serif",
    fontSize: "14px",
    lineHeight: "1.4",
  });
  const status = document.createElement("div");
  status.textContent = "AL: preparing release...";
  panel.appendChild(status);
  const images = document.createElement("div");
  Object.assign(images.style, {
    display: "grid",
    gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
    gap: "8px",
    marginTop: "12px",
  });
  panel.appendChild(images);
  const retryButton = document.createElement("button");
  retryButton.type = "button";
  retryButton.textContent = "Try another CAPTCHA";
  retryButton.hidden = true;
  Object.assign(retryButton.style, {
    marginTop: "12px",
    padding: "8px 12px",
    borderRadius: "8px",
    border: "0",
    cursor: "pointer",
    fontWeight: "600",
  });
  panel.appendChild(retryButton);
  const mount = () => document.documentElement.appendChild(panel);
  if (document.documentElement) mount();
  else document.addEventListener("DOMContentLoaded", mount, { once: true });

  function setStatus(text) {
    status.textContent = text;
  }

  function clearImages() {
    for (const image of images.querySelectorAll("img")) {
      URL.revokeObjectURL(image.src);
    }
    images.replaceChildren();
  }

  function reportFailure(reason) {
    sessionStorage.removeItem(STORAGE_KEY);
    const message = clean(reason) || "AL link resolution failed";
    window.location.href =
      transfer.transferUrl +
      "?pkg_id=" +
      encodeURIComponent(transfer.packageId) +
      "&error=" +
      encodeURIComponent(message);
  }

  async function deflateRaw(text) {
    const stream = new Blob([text])
      .stream()
      .pipeThrough(new CompressionStream("deflate-raw"));
    return new Uint8Array(await new Response(stream).arrayBuffer());
  }

  function base64Url(bytes) {
    let binary = "";
    bytes.forEach((byte) => {
      binary += String.fromCharCode(byte);
    });
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  async function sendLinksToQuasarr(links) {
    const cleanLinks = links.map(clean).filter(Boolean);
    if (!cleanLinks.length) {
      reportFailure("No download links found");
      return;
    }
    const encoded = base64Url(await deflateRaw(cleanLinks.join("\n")));
    sessionStorage.removeItem(STORAGE_KEY);
    window.location.href =
      transfer.transferUrl +
      "?pkg_id=" +
      encodeURIComponent(transfer.packageId) +
      "&links=" +
      encodeURIComponent(encoded);
  }

  async function postForm(url, fields) {
    const response = await fetch(url, {
      method: "POST",
      credentials: "include",
      headers: {
        Accept: "application/json, text/javascript, */*; q=0.01",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
      },
      body: new URLSearchParams(fields).toString(),
    });
    const text = await response.text();
    return { response, text };
  }

  async function postJson(url, fields) {
    const { response, text } = await postForm(url, fields);
    if (!response.ok) throw new Error(`AL request failed (HTTP ${response.status})`);
    try {
      return JSON.parse(text);
    } catch (_error) {
      throw new Error("AL returned an invalid response");
    }
  }

  function resolveSelection() {
    if (!episode) return "cnl";
    const tab = document.querySelector(`#download_${releaseId}`);
    const episodes = tab ? tab.querySelector(".episodes") : null;
    const fallback = String(Math.max(0, episode - 1));
    if (!episodes) return fallback;
    for (const row of episodes.querySelectorAll("a[data-loop]")) {
      const loop = row.getAttribute("data-loop") || "";
      if (!/^\d+$/.test(loop)) continue;
      const label = (row.textContent || "").replace(/\s+/g, " ").trim();
      const match = label.match(
        /^\d+\s+Episode\s+(\d+)(?:\s*-\s*(\d+))?(?=\s*:|\s*$)/
      );
      if (!match) continue;
      const first = Number.parseInt(match[1], 10);
      const last = match[2] ? Number.parseInt(match[2], 10) : first;
      if (first <= episode && episode <= last) return loop;
    }
    return fallback;
  }

  function decryptLinks(content) {
    const items = Array.isArray(content)
      ? content
      : content && typeof content === "object"
        ? Object.values(content)
        : [];
    const links = [];
    for (const item of items) {
      const cnl = item && item.cnl;
      if (!cnl || !cnl.jk || !cnl.crypted) continue;
      const keyChars = Array.from(String(cnl.jk));
      if (keyChars.length <= 16) continue;
      const swapped = keyChars.slice();
      [swapped[15], swapped[16]] = [swapped[16], swapped[15]];
      const key = CryptoJS.enc.Hex.parse(swapped.join(""));
      const encrypted = CryptoJS.enc.Base64.parse(String(cnl.crypted));
      const plain = CryptoJS.AES.decrypt(
        { ciphertext: encrypted },
        key,
        {
          iv: key,
          mode: CryptoJS.mode.CBC,
          padding: CryptoJS.pad.NoPadding,
        }
      ).toString(CryptoJS.enc.Utf8);
      const cleaned = plain.replace(/[\x00\x08]/g, "");
      for (const line of cleaned.split(/\r?\n/)) {
        const link = clean(line);
        if (link) links.push(link);
      }
    }
    return links;
  }

  function buildEnc() {
    const animeIdentifier =
      window.location.pathname.replace(/\/+$/, "").split("/").pop() || "";
    const selection = resolveSelection();
    const request = JSON.stringify([
      "media",
      animeIdentifier,
      "downloads",
      releaseId,
      selection,
    ]);
    return btoa(unescape(encodeURIComponent(request)));
  }

  const enc = buildEnc();
  const postUrl = "/ajax/captcha";
  const captchaBase = "/files/captcha";
  let attempts = 0;

  async function handleCaptchaResult(result) {
    const code = clean(result && result.code);
    const message = result && result.message;
    if (code === "success") {
      if (!result.content) {
        reportFailure("AL CAPTCHA was solved, but no links are available.");
        return;
      }
      setStatus("AL: decrypting links...");
      const links = decryptLinks(result.content);
      if (!links.length) {
        reportFailure("No links found after AL decryption");
        return;
      }
      await sendLinksToQuasarr(links);
      return;
    }
    const messageText = Array.isArray(message) ? message.join(", ") : clean(message);
    if (messageText === "cnl_login") {
      reportFailure("AL login expired");
      return;
    }
    if (attempts >= 3) {
      reportFailure(`AL CAPTCHA failed: ${messageText || code || "unknown error"}`);
      return;
    }
    if (/slowndown/i.test(messageText)) {
      setStatus("AL: CAPTCHAs solved too quickly. Waiting 30 seconds...");
      await new Promise((resolve) => setTimeout(resolve, 30000));
    } else {
      setStatus(
        `AL: CAPTCHA failed${messageText ? ` (${messageText})` : ""}. Loading a new CAPTCHA...`
      );
    }
    await loadCaptcha();
  }

  async function loadCaptcha() {
    attempts += 1;
    retryButton.hidden = true;
    clearImages();
    setStatus(`AL: loading CAPTCHA attempt ${attempts}...`);
    let imageIds;
    try {
      const { response, text } = await postForm(captchaBase, {
        cID: "0",
        rT: "1",
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      imageIds = JSON.parse(text);
    } catch (error) {
      reportFailure(`Could not load AL CAPTCHA: ${error.message}`);
      return;
    }
    if (!Array.isArray(imageIds) || imageIds.length < 2) {
      reportFailure("Unexpected AL CAPTCHA format");
      return;
    }

    setStatus("AL: pick the image that looks different");
    for (const imageId of imageIds) {
      const button = document.createElement("button");
      button.type = "button";
      Object.assign(button.style, {
        padding: "0",
        border: "2px solid transparent",
        borderRadius: "8px",
        overflow: "hidden",
        cursor: "pointer",
        background: "#fff",
      });
      const image = document.createElement("img");
      image.alt = "AL CAPTCHA option";
      Object.assign(image.style, {
        display: "block",
        width: "100%",
        height: "auto",
      });
      button.appendChild(image);
      button.addEventListener("mouseenter", () => {
        button.style.borderColor = "#60a5fa";
      });
      button.addEventListener("mouseleave", () => {
        button.style.borderColor = "transparent";
      });
      button.addEventListener("click", async () => {
        if (button.disabled) return;
        for (const other of images.querySelectorAll("button")) {
          other.disabled = true;
        }
        setStatus("AL: submitting CAPTCHA...");
        try {
          const selected = await postForm(captchaBase, {
            cID: "0",
            pC: String(imageId),
            rT: "2",
          });
          if (!selected.response.ok || clean(selected.text) !== "1") {
            throw new Error("AL rejected the CAPTCHA selection");
          }
          const result = await postJson(postUrl, {
            enc,
            response: "captcha",
            "captcha-idhf": "0",
            "captcha-hf": String(imageId),
          });
          clearImages();
          await handleCaptchaResult(result);
        } catch (error) {
          clearImages();
          retryButton.hidden = false;
          setStatus(`AL: ${error.message}`);
        }
      });
      images.appendChild(button);
      try {
        const imageResponse = await fetch(
          `${captchaBase}?${new URLSearchParams({
            cid: "0",
            hash: String(imageId),
          }).toString()}`,
          { credentials: "include" }
        );
        if (!imageResponse.ok) throw new Error(`HTTP ${imageResponse.status}`);
        image.src = URL.createObjectURL(await imageResponse.blob());
      } catch (error) {
        reportFailure(`Could not load AL CAPTCHA image: ${error.message}`);
        return;
      }
    }
  }

  retryButton.addEventListener("click", () => {
    attempts = Math.max(0, attempts - 1);
    loadCaptcha();
  });

  async function start() {
    setStatus(`AL: checking release ${releaseId}...`);
    try {
      const first = await postJson(postUrl, {
        enc,
        response: "nocaptcha",
      });
      if (clean(first.code) === "success" && first.content) {
        setStatus("AL: CAPTCHA not required, decrypting links...");
        const links = decryptLinks(first.content);
        if (!links.length) {
          reportFailure("No links found after AL decryption");
          return;
        }
        await sendLinksToQuasarr(links);
        return;
      }
      if (clean(first.message) === "cnl_login") {
        reportFailure("AL login expired");
        return;
      }
      await loadCaptcha();
    } catch (error) {
      reportFailure(`AL request failed: ${error.message}`);
    }
  }

  start();
})();
