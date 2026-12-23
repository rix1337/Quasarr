const quasarrUserscriptText = (() => {
  const supported = ["en", ...Object.keys(quasarrUserscriptMessages)];
  const key = "quasarr.userscript.language";
  const request = new URLSearchParams(location.search);
  const preferred = request.get("quasarr_lang");
  let saved;
  try {
    if (supported.includes(preferred)) sessionStorage.setItem(key, preferred);
    saved = sessionStorage.getItem(key);
  } catch {
    // The browser may disable session storage for this site.
  }
  const browser = (navigator.languages || []).map(tag => tag.split("-")[0])
    .find(code => supported.includes(code));
  const language = [preferred, saved, browser].find(code => supported.includes(code)) || "en";
  const messages = quasarrUserscriptMessages[language] || {};
  const translate = (message, values = {}) =>
    (Object.hasOwn(messages, message) ? messages[message] : message)
      .replace(/\{(\w+)\}/g, (token, name) => Object.hasOwn(values, name) ? values[name] : token);
  translate.language = language;
  return translate;
})();
