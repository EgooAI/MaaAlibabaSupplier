// @vitest-environment happy-dom
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { COMPOSE_TRANSLATION_MAX_CHARS } from "@/domain/contract.generated";
import { useComposeTranslation } from "@/features/chat/workspace/useComposeTranslation";

const mocks = vi.hoisted(() => ({ composeTranslation: vi.fn() }));
vi.mock("@/features/account/AccountProvider", () => ({
  useAccountBackend: () => mocks,
  AccountChangedError: class AccountChangedError extends Error {},
}));

let root: Root;
let container: HTMLDivElement;

function Harness({ initial }: { initial: string }) {
  const [value, setValue] = useState(initial);
  const translation = useComposeTranslation("42", value, setValue);
  return <>
    <textarea aria-label="draft" value={value} onChange={(event) => setValue(event.target.value)} />
    <output data-draft>{value}</output>
    <button disabled={!value.trim() || translation.loading || translation.tooLong} onClick={() => void translation.translate()}>翻译</button>
    {translation.applied ? <button onClick={translation.undo}>撤销</button> : null}
    {translation.error ? <div role="alert">{translation.error}</div> : null}
    {translation.tooLong ? <div role="status">too long</div> : null}
  </>;
}

const draft = () => container.querySelector("[data-draft]")!.textContent;
const button = (name: string) => [...container.querySelectorAll("button")].find((item) => item.textContent === name);
async function edit(text: string) {
  const input = container.querySelector("textarea")!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(input, text);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  mocks.composeTranslation.mockReset();
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe("useComposeTranslation", () => {
  it("replaces the draft with the translation and undoes back to the original draft", async () => {
    mocks.composeTranslation.mockResolvedValueOnce({ translation: "First" }).mockResolvedValueOnce({ translation: "Second" });
    await act(async () => root.render(<Harness initial="my draft" />));
    await edit("你好");
    await act(async () => button("翻译")!.click());
    expect(mocks.composeTranslation).toHaveBeenLastCalledWith("42", "你好");
    expect(draft()).toBe("First");

    await act(async () => button("翻译")!.click());
    expect(draft()).toBe("Second");
    await act(async () => button("撤销")!.click());
    expect(draft()).toBe("你好");
    expect(button("撤销")).toBeUndefined();
  });

  it("offers no undo once the draft was edited after the translation", async () => {
    mocks.composeTranslation.mockResolvedValueOnce({ translation: "First" });
    await act(async () => root.render(<Harness initial="你好" />));
    await act(async () => button("翻译")!.click());
    expect(button("撤销")).toBeDefined();

    await edit("First, edited");
    expect(button("撤销")).toBeUndefined();
  });

  it("shows the failure and keeps the draft", async () => {
    mocks.composeTranslation.mockRejectedValueOnce(new Error("AI 暂不可用"));
    await act(async () => root.render(<Harness initial="keep me" />));
    await act(async () => button("翻译")!.click());
    expect(container.querySelector('[role="alert"]')?.textContent).toBe("AI 暂不可用");
    expect(draft()).toBe("keep me");
  });

  it("refuses a draft beyond the translation limit without calling the service", async () => {
    await act(async () => root.render(<Harness initial={"长".repeat(COMPOSE_TRANSLATION_MAX_CHARS + 1)} />));
    expect(container.querySelector('[role="status"]')?.textContent).toBe("too long");
    expect(button("翻译")!.disabled).toBe(true);
    await act(async () => button("翻译")!.click());
    expect(mocks.composeTranslation).not.toHaveBeenCalled();
  });

  it("disables translation for an empty draft", async () => {
    await act(async () => root.render(<Harness initial="   " />));
    expect(button("翻译")!.disabled).toBe(true);
  });

  it("ignores a result that arrives after the conversation was left", async () => {
    let finish!: (value: { translation: string }) => void;
    mocks.composeTranslation.mockReturnValueOnce(new Promise((done) => { finish = done; }));
    const onDraftChange = vi.fn();
    function Controller() {
      const translation = useComposeTranslation("42", "你好", onDraftChange);
      return <button onClick={() => void translation.translate()}>翻译</button>;
    }
    await act(async () => root.render(<Controller />));
    await act(async () => button("翻译")!.click());

    await act(async () => root.unmount());
    root = createRoot(container);
    await act(async () => finish({ translation: "late" }));
    expect(onDraftChange).not.toHaveBeenCalled();
  });
});
