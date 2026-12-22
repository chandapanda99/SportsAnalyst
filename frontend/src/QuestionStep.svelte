<script lang="ts">
  import {hint} from './hint';

  /** The step number shown on the card, such as "5". */
  export let step: string;
  export let activeSport = '';
  export let question: string;
  /** The example most recently copied into the question, so a domain change can swap it for a matching one. */
  export let lastSuggestedQuestion: string;
  export let questionExamples: string[];
  export let showAllQuestionExamples: boolean;
  // An example situation from this sport, so the hint never mentions another sport's terms.
  $: situation = ['nba', 'mbb', 'wbb'].includes(activeSport) ? 'the fourth quarter or close games'
      : activeSport === 'soccer' ? 'set pieces or the second half' : 'third downs or the red zone';
</script>

<div class="question-field">
  <div class="scope-heading">
    <div><span class="eyebrow step-label"><b class="step-number">{step}</b>Question</span>
      <h3 id="question-heading"><label for="investigation-question">What do you want to know?</label></h3></div>
  </div>
  <p class="section-help">Ask what changed or why. Naming a situation, such as {situation}, focuses the report.</p>
  <textarea id="investigation-question" bind:value={question} rows="3" placeholder="Type your question, or start from an example below"></textarea>
  <span class="question-examples-label" id="question-examples-label">Examples</span>
  <div class="question-examples" role="group" aria-labelledby="question-examples-label">
    {#each questionExamples.slice(0, showAllQuestionExamples ? questionExamples.length : 3) as example}
      <button type="button" use:hint={'Use this question. It replaces the text above, and you can edit it.'} on:click={() => { question = example; lastSuggestedQuestion = example; }}>{example}</button>
    {/each}
    {#if questionExamples.length > 3}
      <button class="question-more" type="button" aria-expanded={showAllQuestionExamples} use:hint={'More questions that suit the focus you chose.'}
              on:click={() => showAllQuestionExamples = !showAllQuestionExamples}>
        {showAllQuestionExamples ? 'Show fewer examples' : `Show ${questionExamples.length - 3} more examples`}
      </button>
    {/if}
  </div>
</div>
