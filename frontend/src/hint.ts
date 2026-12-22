import type {Action} from 'svelte/action';

/** One bubble is shared by every control, so two explanations are never open at once. */
const HOVER_DELAY = 400;
const GAP = 8;
let bubble: HTMLDivElement | undefined;
let owner: HTMLElement | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
let lastPointerDown = -Infinity;

function createBubble() {
  const element = document.createElement('div');
  element.className = 'hint-bubble';
  // The control already carries this text as its description, so screen readers do not hear it twice.
  element.setAttribute('aria-hidden', 'true');
  element.setAttribute('popover', 'manual');
  element.hidden = true;
  document.addEventListener('pointerdown', event => {
    lastPointerDown = performance.now();
    if (owner && !owner.contains(event.target as Node)) hideHint();
  }, true);
  document.addEventListener('keydown', event => {if (event.key === 'Escape') hideHint();}, true);
  window.addEventListener('scroll', () => hideHint(), {capture: true, passive: true});
  window.addEventListener('resize', () => hideHint());
  return element;
}

function place(element: HTMLElement, target: HTMLElement) {
  const box = target.getBoundingClientRect();
  const width = element.offsetWidth, height = element.offsetHeight;
  const left = Math.min(Math.max(GAP, box.left + box.width / 2 - width / 2), Math.max(GAP, window.innerWidth - width - GAP));
  const above = box.top - height - GAP;
  element.style.left = `${Math.round(left)}px`;
  element.style.top = `${Math.round(above >= GAP ? above : box.bottom + GAP)}px`;
}

export function showHint(target: HTMLElement, text: string) {
  clearTimeout(timer);
  if (!text || !target.isConnected) return;
  bubble ??= createBubble();
  // Inside the app shell the bubble takes the current sport's colors.
  if (!bubble.isConnected) (document.querySelector('.app-shell') ?? document.body).append(bubble);
  owner = target;
  bubble.textContent = text;
  bubble.hidden = false;
  // The top layer keeps the bubble above open dialogs and outside scrolling panels.
  if (bubble.showPopover) {
    if (bubble.matches(':popover-open')) bubble.hidePopover();
    bubble.showPopover();
  }
  place(bubble, target);
}

export function hideHint(target?: HTMLElement) {
  if (target && owner !== target) return;
  clearTimeout(timer);
  owner = null;
  if (!bubble || bubble.hidden) return;
  if (bubble.hidePopover && bubble.matches(':popover-open')) bubble.hidePopover();
  bubble.hidden = true;
}

export const hintShownFor = (target: HTMLElement) => owner === target && !!bubble && !bubble.hidden;

/** Gives a control its explanation for screen readers only, where the bubble belongs to a larger area around it. */
export const describe: Action<HTMLElement, string | null | undefined> = (node, initial) => {
  const update = (text: string | null | undefined) => text ? node.setAttribute('aria-description', text) : node.removeAttribute('aria-description');
  update(initial);
  return {update};
};

/** Says what a control does on hover or keyboard focus. Touch has no hover, so taps only press the control. */
export const hint: Action<HTMLElement, string | null | undefined> = (node, initial) => {
  let text = initial ?? '';
  const setDescription = () => text ? node.setAttribute('aria-description', text) : node.removeAttribute('aria-description');
  const queue = (delay: number) => {
    clearTimeout(timer);
    // An open list or menu already shows its own content next to the control.
    timer = setTimeout(() => {if (node.getAttribute('aria-expanded') !== 'true' || node.tagName !== 'INPUT') showHint(node, text);}, delay);
  };
  const enter = (event: PointerEvent) => {if (text && event.pointerType !== 'touch') queue(HOVER_DELAY);};
  const leave = () => {
    clearTimeout(timer);
    hideHint(node);
  };
  const focus = () => {if (text && performance.now() - lastPointerDown > 600) queue(HOVER_DELAY);};
  node.addEventListener('pointerenter', enter);
  node.addEventListener('pointerleave', leave);
  node.addEventListener('pointerdown', leave);
  node.addEventListener('input', leave);
  node.addEventListener('focusin', focus);
  node.addEventListener('focusout', leave);
  setDescription();
  return {
    update(next) {
      if (text === (next ?? '')) return;
      text = next ?? '';
      setDescription();
      if (hintShownFor(node)) text ? showHint(node, text) : hideHint(node);
    },
    destroy() {
      leave();
      for (const [name, listener] of [['pointerenter', enter], ['pointerleave', leave], ['pointerdown', leave], ['input', leave],
        ['focusin', focus], ['focusout', leave]] as const) node.removeEventListener(name, listener as EventListener);
    }
  };
};
