<script lang="ts">
  import Icon from './Icon.svelte';
  import {describe, hideHint, hintShownFor, showHint} from './hint';

  interface Props {
    /** The explanation shown in the bubble. */
    text: string;
    /** What is being explained; it names the button for screen readers. */
    label: string;
    /** Shows the label itself as a dotted-underlined term instead of an info icon. */
    term?: boolean;
  }

  let {text, label, term = false}: Props = $props();
  let button = $state<HTMLButtonElement>();
  let openedByPress = false;

  function enter(event: PointerEvent) {
    if (event.pointerType !== 'touch' && button) showHint(button, text);
  }

  function leave(event: PointerEvent) {
    if (event.pointerType !== 'touch' && !openedByPress && button) hideHint(button);
  }

  function toggle(event: MouseEvent) {
    event.preventDefault();
    event.stopPropagation();
    if (!button) return;
    // A click while the hover bubble is up keeps it open; a second click closes it.
    if (openedByPress && hintShownFor(button)) {
      openedByPress = false;
      hideHint(button);
    } else {
      openedByPress = true;
      showHint(button, text);
    }
  }

  function close() {
    openedByPress = false;
    if (button) hideHint(button);
  }

  $effect(() => () => {if (button) hideHint(button);});
</script>

{#if text}<button bind:this={button} type="button" class={term ? 'help-term' : 'help-tip'} aria-label={term ? undefined : `About ${label}`}
  use:describe={text} onpointerenter={enter} onpointerleave={leave} onclick={toggle}
  onfocus={() => button?.matches(':focus-visible') && showHint(button, text)} onblur={close}>{#if term}{label}{:else}<Icon name="info-circle" size={15}/>{/if}</button>{:else if term}{label}{/if}
