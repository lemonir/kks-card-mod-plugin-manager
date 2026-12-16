import zhCN from "/web/i18n/zh-CN.js";
import zhTW from "/web/i18n/zh-TW.js";
import en from "/web/i18n/en.js";
import ja from "/web/i18n/ja.js";

export const SUPPORTED_LANGUAGES = ["zh-CN", "zh-TW", "en", "ja"];

export const LANGUAGE_OPTIONS = [
  { code: "auto", nativeName: null },
  { code: "zh-CN", nativeName: "简体中文" },
  { code: "zh-TW", nativeName: "繁體中文" },
  { code: "en", nativeName: "English" },
  { code: "ja", nativeName: "日本語" },
];

const DICTS = {
  "zh-CN": zhCN,
  "zh-TW": zhTW,
  en,
  ja,
};

let prefLanguage = "auto";
let systemLanguage = "en";
let activeLanguage = "en";
const listeners = new Set();

export function normalizeLanguage(raw, fallback = "en") {
  const s = String(raw || "").trim().replace(/_/g, "-").toLowerCase();
  if (!s) return fallback;
  const primary = s.split("-", 1)[0];
  if (primary === "zh" || s.includes("chinese")) {
    if (/(hant|-tw|-hk|-mo|traditional|taiwan|hong kong|macau)/.test(s)) return "zh-TW";
    return "zh-CN";
  }
  if (primary === "ja" || primary === "jpn" || s.includes("japanese")) return "ja";
  if (primary === "en" || s.includes("english")) return "en";
  return fallback;
}

export function detectBrowserLanguage() {
  const list = Array.isArray(navigator.languages) && navigator.languages.length
    ? navigator.languages
    : [navigator.language || "en"];
  for (const item of list) {
    const matched = normalizeLanguage(item, "");
    if (matched) return matched;
  }
  return "en";
}

export function resolveLanguage(pref, osLang = systemLanguage) {
  if (SUPPORTED_LANGUAGES.includes(pref)) return pref;
  if (SUPPORTED_LANGUAGES.includes(osLang)) return osLang;
  return detectBrowserLanguage();
}

export function initI18n(configLang = "auto", osLang = "") {
  systemLanguage = SUPPORTED_LANGUAGES.includes(osLang) ? osLang : detectBrowserLanguage();
  prefLanguage = prefValid(configLang) ? configLang : "auto";
  activeLanguage = resolveLanguage(prefLanguage, systemLanguage);
  applyDocumentLang();
  return activeLanguage;
}

function prefValid(v) {
  return v === "auto" || SUPPORTED_LANGUAGES.includes(v);
}

function applyDocumentLang() {
  document.documentElement.lang = activeLanguage;
}

export function getLanguagePref() {
  return prefLanguage;
}

export function getSystemLanguage() {
  return systemLanguage;
}

export function getActiveLanguage() {
  return activeLanguage;
}

export function getLanguageNativeName(code) {
  const hit = LANGUAGE_OPTIONS.find((x) => x.code === code);
  return hit?.nativeName || code;
}

export function setActiveLanguagePref(pref) {
  prefLanguage = prefValid(pref) ? pref : "auto";
  const next = resolveLanguage(prefLanguage, systemLanguage);
  const changed = next !== activeLanguage;
  activeLanguage = next;
  applyDocumentLang();
  localStorage.setItem("cmm_lang_v2", prefLanguage);
  if (changed) {
    for (const fn of listeners) {
      try { fn(activeLanguage, prefLanguage); } catch {}
    }
  }
  return activeLanguage;
}

export function onLanguageChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function t(key, vars = null) {
  const dict = DICTS[activeLanguage] || DICTS.en;
  let tpl = dict[key];
  if (tpl === undefined) tpl = DICTS.en[key];
  if (tpl === undefined) tpl = DICTS["zh-CN"][key];
  if (tpl === undefined) return key;
  if (!vars || typeof vars !== "object") return tpl;
  return String(tpl).replace(/\{(\w+)\}/g, (_, k) => (vars[k] !== undefined && vars[k] !== null ? String(vars[k]) : ""));
}

export function translateShellDom() {
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.dataset.i18n;
    if (key) el.textContent = t(key);
  });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    const key = el.dataset.i18nTitle;
    if (key) el.title = t(key);
  });
  document.querySelectorAll("[data-i18n-aria]").forEach((el) => {
    const key = el.dataset.i18nAria;
    if (key) el.setAttribute("aria-label", t(key));
  });
}
