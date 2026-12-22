<script lang="ts">
  import {hint} from './hint';

  /** Shown on first use and from How it works; once hidden, the form starts straight away. */
  export let showGuidance: boolean;
  export let dismissGuidance: () => void;
  /** Whether the form shows its Report type step; the guide lists the same steps, with the same numbers, as the cards below. */
  export let kindStep = true;

  const allSteps = [
    {title: 'Report type', detail: 'Team or player; change over time or head-to-head.'},
    {title: 'Subject', detail: 'Who the report is about.'},
    {title: 'Time frame', detail: 'The seasons or parts of a season to compare.'},
    {title: 'Focus', detail: 'The area of the game and the metrics to compare.'},
    {title: 'Question', detail: 'What you want explained. Then run it.'}
  ];
  $: steps = kindStep ? allSteps : allSteps.slice(1);
</script>

{#if showGuidance}
  <section class="getting-started compact-guide" id="getting-started" tabindex="-1" aria-label="How it works">
    <div class="guide-head">
      <div>
        <h2>See what changed. Understand why.</h2>
        <p>Fill in the {steps.length} steps below, top to bottom. The brief on the right shows what will run and what is still missing.
          Data the analysis needs downloads when you run it. You get a direct answer, the findings behind it, charts and example plays, including ones that point the other way.</p>
      </div>
      <button type="button" use:hint={'You can open it again with How it works.'} on:click={dismissGuidance}>Hide guide</button>
    </div>
    <ol class="guide-steps">
      {#each steps as step, index}
        <li><b>{index + 1}</b><span><strong>{step.title}</strong>{step.detail}</span></li>
      {/each}
    </ol>
  </section>
{:else}
  <h2 class="sr-only">Build your analysis</h2>
{/if}
