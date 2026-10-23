/* Clicker4AI — UI strings. No dependencies.
 *
 * Every language is one file, web/i18n/<code>.json, listed in
 * web/i18n/languages.json. en.json holds every key the app uses and stands
 * in for any key a translation lacks, so a partial translation still works.
 * A value is a string with {name} placeholders, or — for a count — an
 * object of plural forms keyed as Intl.PluralRules names them for that
 * language ("one", "few", "many", "other"…), chosen by the `n` parameter.
 * scripts/i18n_check.py checks the files against app.js.
 */
"use strict";

const I18N = { lang: "en", languages: { en: "English" }, en: {}, cur: {} };
const LANG_KEY = "c4ai_lang";

// the saved choice, else the first of the browser's languages we have
// (exact tag, then its base: "pl-PL" → "pl"), else English
function pickLang(available) {
  const saved = localStorage.getItem(LANG_KEY);
  if (saved && available[saved]) return saved;
  for (const tag of navigator.languages || [navigator.language || ""]) {
    if (available[tag]) return tag;
    const base = String(tag).split("-")[0].toLowerCase();
    if (available[base]) return base;
  }
  return "en";
}

let _i18nPromise = null;
function loadI18n() {
  if (!_i18nPromise) {
    const get = (f) => fetch("/i18n/" + f).then((r) => (r.ok ? r.json() : {})).catch(() => ({}));
    _i18nPromise = (async () => {
      I18N.languages = { en: "English", ...await get("languages.json") };
      I18N.lang = pickLang(I18N.languages);
      [I18N.en, I18N.cur] = await Promise.all([get("en.json"),
        I18N.lang === "en" ? null : get(I18N.lang + ".json")]);
      if (!I18N.cur) I18N.cur = I18N.en;
      document.documentElement.lang = I18N.lang;
      // the server was out of reach: the next boot tries again
      if (!Object.keys(I18N.en).length) _i18nPromise = null;
    })();
  }
  return _i18nPromise;
}

// a new language takes effect on a reload: every screen is drawn again
function setLang(code) {
  localStorage.setItem(LANG_KEY, code);
  location.reload();
}

function i18nPick(key, params) {
  let v = I18N.cur[key], lang = I18N.lang;
  if (v == null) { v = I18N.en[key]; lang = "en"; }
  if (v == null) return key;   // a missing key shows as itself
  if (typeof v === "object") {
    const n = Number(params?.n ?? 0);
    v = v[new Intl.PluralRules(lang).select(n)] ?? v.other ?? key;
  }
  return String(v);
}

// t("key", {n: 2, name: "x"}) → the text with its placeholders filled in
function t(key, params) {
  const s = i18nPick(key, params);
  return params ? s.replace(/\{(\w+)\}/g, (m, k) => (k in params ? String(params[k]) : m)) : s;
}

// The same, for a text with nodes in it (a <code>, a link): an array of
// strings and nodes, ready to be children of el()
function tn(key, params) {
  const out = [];
  for (const part of i18nPick(key, params).split(/(\{\w+\})/)) {
    const k = part.match(/^\{(\w+)\}$/)?.[1];
    if (k && params && k in params) out.push(params[k]?.nodeType ? params[k] : String(params[k]));
    else if (part) out.push(part);
  }
  return out;
}
