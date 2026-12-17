/** Calls `onoutside` when a pointer press lands outside the node, so open popups close when clicked off. */
export function clickOutside(node: HTMLElement, onoutside: () => void) {
  let handler = onoutside;
  const press = (event: PointerEvent) => {
    if (!node.contains(event.target as Node)) handler();
  };
  document.addEventListener('pointerdown', press, true);
  return {
    update(next: () => void) { handler = next; },
    destroy() { document.removeEventListener('pointerdown', press, true); }
  };
}
