// tests/test_print_upload.js

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const template = fs.readFileSync(path.join(__dirname, "../templates/index.html"), "utf8");
const script = template.match(/<script type="module">([\s\S]*?)<\/script>/)[1]
  .replace(/import \{ lockScroll \} from .*?;/, "");
const scrollLock = fs.readFileSync(path.join(__dirname, "../static/scroll-lock.js"), "utf8")
  .replace("export function lockScroll", "function lockScroll");

function setup() {
  const elements = new Map();
  const scrolls = [];
  const focusCalls = [];
  const windowListeners = new Map();

  function style() {
    const values = new Map();
    const camel = (name) => name.replace(/-([a-z])/g, (_, char) => char.toUpperCase());
    return {
      getPropertyValue(name) { return this[camel(name)] || ""; },
      getPropertyPriority(name) { return values.get(name) || ""; },
      setProperty(name, value, priority) {
        this[camel(name)] = value;
        values.set(name, priority || "");
      },
      removeProperty(name) {
        delete this[camel(name)];
        values.delete(name);
      },
    };
  }

  function element(selector) {
    if (elements.has(selector)) return elements.get(selector);
    const listeners = new Map();
    const item = {
      disabled: false, textContent: "", open: false,
      addEventListener(name, callback) { listeners.set(name, callback); },
      emit(name, event = {}) { return listeners.get(name)?.(event); },
      querySelector: () => element(`${selector} button`),
      focus(options) { focusCalls.push(options); },
      showModal() { this.open = true; },
      close() { this.open = false; this.emit("close"); },
      getBoundingClientRect: () => ({ left: 16, right: 359, top: 100, bottom: 480 }),
    };
    elements.set(selector, item);
    return item;
  }

  const bodyStyle = style();
  bodyStyle.overflow = "auto";
  bodyStyle.paddingRight = "4px";
  element(".print-upload-form button").textContent = "Роздрукувати";
  const context = vm.createContext({
    document: {
      querySelector: element,
      body: { style: bodyStyle },
      documentElement: { clientWidth: 375, style: style() },
    },
    window: {
      scrollX: 0, scrollY: 200, innerWidth: 375,
      addEventListener(name, callback) { windowListeners.set(name, callback); },
      scrollTo: (x, y) => scrolls.push([x, y]),
    },
    getComputedStyle: () => ({ paddingRight: "4px" }),
  });
  vm.runInContext(`${scrollLock}\n${script}`, context);
  return {
    element, bodyStyle, scrolls, focusCalls,
    open: element("#print-upload-open"),
    close: element("#print-upload-close"),
    dialog: element("#print-upload-dialog"),
    lock: () => vm.runInContext("lockScroll()", context),
    emitWindow: (name, event) => windowListeners.get(name)?.(event),
  };
}

test("opening locks the background; closing restores styles, scroll and focus", () => {
  const page = setup();
  page.open.emit("click");
  assert.equal(page.dialog.open, true);
  assert.equal(page.bodyStyle.position, "fixed");
  assert.equal(page.bodyStyle.top, "-200px");
  assert.equal(page.bodyStyle.overflow, "hidden");
  page.close.emit("click");
  assert.equal(page.dialog.open, false);
  assert.equal(page.bodyStyle.position, undefined);
  assert.equal(page.bodyStyle.overflow, "auto");
  assert.equal(page.bodyStyle.paddingRight, "4px");
  assert.deepEqual(page.scrolls, [[0, 200]]);
  assert.equal(page.focusCalls.at(-1).preventScroll, true);
});

test("native close events release the lock, including Escape and repeated opening", () => {
  const page = setup();
  for (let attempt = 0; attempt < 2; attempt++) {
    page.open.emit("click");
    page.open.emit("click");
    page.dialog.close();
    assert.equal(page.bodyStyle.position, undefined);
  }
  assert.equal(page.scrolls.length, 2);
});

test("backdrop closes only when both pointer down and click start outside", () => {
  const page = setup();
  const outside = { target: page.dialog, clientX: 4, clientY: 80 };
  const inside = { target: page.dialog, clientX: 180, clientY: 200 };
  page.open.emit("click");
  page.dialog.emit("pointerdown", inside);
  page.dialog.emit("click", outside);
  assert.equal(page.dialog.open, true);
  page.dialog.emit("pointerdown", outside);
  page.dialog.emit("click", outside);
  assert.equal(page.dialog.open, false);
  assert.equal(page.bodyStyle.position, undefined);
});

test("closing print does not release another dialog's scroll lock", () => {
  const page = setup();
  page.open.emit("click");
  const releaseOther = page.lock();
  page.close.emit("click");
  assert.equal(page.bodyStyle.position, "fixed");
  releaseOther();
  assert.equal(page.bodyStyle.position, undefined);
  assert.deepEqual(page.scrolls, [[0, 200]]);
});

test("opening failure restores the background", () => {
  const page = setup();
  page.dialog.showModal = () => { throw new Error("test open failure"); };
  assert.throws(() => page.open.emit("click"), /test open failure/);
  assert.equal(page.bodyStyle.position, undefined);
  assert.equal(page.bodyStyle.overflow, "auto");
});

test("submit disables the button and blocks a repeated submission", () => {
  const page = setup();
  const form = page.element(".print-upload-form");
  let prevented = 0;
  const event = { preventDefault() { prevented++; } };
  page.open.emit("click");
  form.emit("submit", event);
  assert.equal(prevented, 0);
  assert.equal(form.querySelector().disabled, true);
  assert.equal(form.querySelector().textContent, "Передаємо файл на друк…");
  form.emit("submit", event);
  assert.equal(prevented, 1);
});

test("returning from browser history resets the pending state for another print", () => {
  const page = setup();
  const form = page.element(".print-upload-form");
  let prevented = 0;
  const event = { preventDefault() { prevented++; } };
  form.emit("submit", event);
  page.emitWindow("pageshow", { persisted: true });
  assert.equal(form.querySelector().disabled, false);
  assert.equal(form.querySelector().textContent, "Роздрукувати");
  assert.equal(page.element("#print-upload-status").textContent, "");
  form.emit("submit", event);
  assert.equal(prevented, 0);
});
