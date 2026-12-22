<script lang="ts">
  import {hint} from './hint';
  import { createEventDispatcher, tick } from 'svelte';
  import { api } from './api';
  import type { ModelProviderId, ModelSettings, ModelSettingsUpdate } from './types';

  export let open = false;

  const dispatch = createEventDispatcher<{
    checking: boolean;
    applied: ModelSettings;
    failed: string;
    close: void;
  }>();

  let dialog: HTMLDialogElement;
  let settings: ModelSettings | null = null;
  let loadError = '';
  let error = '';
  let errorField: string | null = null;
  let notice = '';
  let saving = false;
  let wasOpen = false;

  let provider: ModelProviderId = 'azure_foundry';
  let endpoint = '';
  let model = '';
  let chatModel = '';
  let reasoningEffort = '';
  let chatReasoningEffort = '';
  let authentication: 'api_key' | 'azure_identity' = 'api_key';
  let apiKey = '';
  let ollamaBaseUrl = '';
  let ollamaModel = '';

  // Optional per-role overrides. Blank uses the analysis model and its reasoning effort.
  type Role = 'planner' | 'synthesis' | 'review';
  const ROLES: Array<{id: Role; label: string; short: string; hint: string}> = [
    {id: 'planner', label: 'Research planner', short: 'Planner', hint: 'Chooses and runs the research calculations.'},
    {id: 'synthesis', label: 'Report writer', short: 'Writer', hint: 'Writes the report from the evidence.'},
    {id: 'review', label: 'Claim reviewer', short: 'Reviewer', hint: 'Checks each claim against the evidence.'}
  ];
  const ADVANCED_FIELDS = [...ROLES.flatMap(role => [`${role.id}_model`, `${role.id}_reasoning_effort`]),
    'model_timeout_seconds', 'model_max_retries', 'ollama_num_ctx'];
  let roles: Record<Role, {model: string; effort: string}> = {
    planner: {model: '', effort: ''}, synthesis: {model: '', effort: ''}, review: {model: '', effort: ''}
  };
  let timeoutSeconds: number | null = null;
  let maxRetries: number | null = null;
  let numCtx: number | null = null;
  let advancedOpen = false;

  $: if (open !== wasOpen) {
    wasOpen = open;
    if (open) void show(); else hide();
  }
  $: editable = settings?.editable ?? false;
  $: providerLabel = settings?.providers.find(item => item.id === provider)?.label ?? provider;

  function fill(next: ModelSettings) {
    settings = next;
    provider = next.provider === 'ollama' ? 'ollama' : 'azure_foundry';
    endpoint = next.foundry_endpoint;
    model = next.model;
    chatModel = next.chat_model;
    reasoningEffort = next.reasoning_effort;
    chatReasoningEffort = next.chat_reasoning_effort;
    authentication = next.foundry_authentication;
    apiKey = '';
    ollamaBaseUrl = next.ollama_base_url;
    ollamaModel = next.ollama_model;
    roles = {
      planner: {model: next.planner_model ?? '', effort: next.planner_reasoning_effort ?? ''},
      synthesis: {model: next.synthesis_model ?? '', effort: next.synthesis_reasoning_effort ?? ''},
      review: {model: next.review_model ?? '', effort: next.review_reasoning_effort ?? ''}
    };
    timeoutSeconds = next.model_timeout_seconds ?? null;
    maxRetries = next.model_max_retries ?? null;
    numCtx = next.ollama_num_ctx ?? null;
    advancedOpen ||= ROLES.some(role => roles[role.id].model || roles[role.id].effort);
  }

  function whole(value: number | null | undefined): number | undefined {
    // An emptied number box keeps the current value.
    return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
  }

  async function show() {
    error = loadError = notice = '';
    errorField = null;
    await tick();
    if (dialog && !dialog.open) {
      if (typeof dialog.showModal === 'function') dialog.showModal(); else dialog.setAttribute('open', '');
    }
    try {
      fill(await api.modelSettings());
    } catch (reason) {
      loadError = reason instanceof Error ? reason.message : String(reason);
    }
  }

  function hide() {
    if (dialog?.open) {
      if (typeof dialog.close === 'function') dialog.close(); else dialog.removeAttribute('open');
    }
  }

  function close() {
    if (saving) return;
    open = false;
    dispatch('close');
  }

  function update(): ModelSettingsUpdate {
    const roleModels = Object.fromEntries(ROLES.map(role => [`${role.id}_model`, roles[role.id].model]));
    if (provider === 'ollama') {
      return {provider, ollama_base_url: ollamaBaseUrl, ollama_model: ollamaModel, ...roleModels, ollama_num_ctx: whole(numCtx)};
    }
    return {
      provider, foundry_endpoint: endpoint, model, chat_model: chatModel,
      reasoning_effort: reasoningEffort, chat_reasoning_effort: chatReasoningEffort,
      ...roleModels,
      ...Object.fromEntries(ROLES.map(role => [`${role.id}_reasoning_effort`, roles[role.id].effort])),
      model_timeout_seconds: whole(timeoutSeconds), model_max_retries: whole(maxRetries),
      ...(authentication === 'api_key' && apiKey.trim() ? {foundry_api_key: apiKey.trim()} : {}),
      ...(authentication === 'azure_identity' && settings?.foundry_api_key_set ? {clear_api_key: true} : {})
    };
  }

  async function save() {
    if (saving || !editable) return;
    error = notice = '';
    errorField = null;
    saving = true;
    dispatch('checking', true);
    try {
      const result = await api.saveModelSettings(update());
      if (result.ok) {
        fill(result.settings);
        notice = result.warning || `Connected to ${result.settings.provider_label}. New reports will use these settings.`;
        dispatch('applied', result.settings);
      } else {
        error = result.error || 'The connection check failed.';
        errorField = result.field ?? null;
        if (errorField && ADVANCED_FIELDS.includes(errorField)) advancedOpen = true;
        dispatch('failed', error);
        await tick();
        dialog?.querySelector<HTMLElement>(errorField ? `[data-field="${errorField}"]` : '.model-settings-error')?.focus();
      }
    } catch (reason) {
      error = reason instanceof Error ? reason.message : String(reason);
      dispatch('failed', error);
    } finally {
      saving = false;
      dispatch('checking', false);
    }
  }
</script>

<dialog bind:this={dialog} class="model-settings" aria-labelledby="model-settings-title" aria-describedby="model-settings-summary"
        on:cancel|preventDefault={close}
        on:click={(event) => { if (event.target === dialog) close(); }}>
  <form method="dialog" on:submit|preventDefault={save} aria-busy={saving}>
    <header>
      <div>
        <span class="eyebrow">AI model</span>
        <h2 id="model-settings-title">Model connection</h2>
      </div>
      <button class="text-button" type="button" use:hint={'Close without saving.'} on:click={close} disabled={saving}>Close</button>
    </header>
    <p id="model-settings-summary" class="model-settings-help">
      Choose the AI provider that plans and writes your reports. Saving checks the connection with one short request first;
      if it fails, the current connection stays in use. Reports already running finish with the model they started with.
    </p>

    {#if loadError}
      <div class="error model-settings-error" role="alert" tabindex="-1">Couldn't load the model settings. {loadError}</div>
    {:else if !settings}
      <p class="model-settings-help" role="status">Loading the current settings…</p>
    {:else}
      {#if !editable}
        <p class="model-settings-note" role="note">{settings.read_only_reason}</p>
      {/if}
      <fieldset disabled={!editable || saving}>
        <label>Provider
          <select use:hint={'Where the AI model runs: Azure in the cloud, or Ollama on your own computer.'} bind:value={provider} data-field="provider">
            {#each settings.providers as option}<option value={option.id}>{option.label}</option>{/each}
          </select>
        </label>

        {#if provider === 'azure_foundry'}
          <label>Endpoint
            <input type="url" bind:value={endpoint} data-field="foundry_endpoint" required autocomplete="off" spellcheck="false"
                   placeholder="https://your-resource.openai.azure.com/openai/v1/"
                   aria-invalid={errorField === 'foundry_endpoint'} aria-describedby="endpoint-hint"/>
            <small id="endpoint-hint">The resource's OpenAI v1 address, ending in /openai/v1/.</small>
          </label>
          <div class="model-settings-pair">
            <label>Analysis deployment
              <input use:hint={'The name you gave the model’s deployment in Azure. It plans and writes your reports.'} bind:value={model} data-field="model" required autocomplete="off" spellcheck="false"
                     aria-invalid={errorField === 'model'}/>
            </label>
            <label>Reasoning effort
              <select use:hint={'How much the model thinks before it answers. Higher is slower and costs more.'} bind:value={reasoningEffort} data-field="reasoning_effort" aria-invalid={errorField === 'reasoning_effort'}>
                <option value="">Model default</option>
                {#each settings.reasoning_efforts as effort}<option value={effort}>{effort}</option>{/each}
              </select>
            </label>
          </div>
          <div class="model-settings-pair">
            <label>Wording deployment <span class="optional">optional</span>
              <input bind:value={chatModel} data-field="chat_model" autocomplete="off" spellcheck="false"
                     placeholder="Same as analysis" aria-invalid={errorField === 'chat_model'} aria-describedby="chat-hint"/>
              <small id="chat-hint">Used for summaries and follow-up wording only.</small>
            </label>
            <label>Wording reasoning
              <select use:hint={'The same setting for the wording deployment. Enter that deployment first.'} bind:value={chatReasoningEffort} data-field="chat_reasoning_effort" disabled={!chatModel.trim()}
                      aria-invalid={errorField === 'chat_reasoning_effort'}>
                <option value="">Model default</option>
                {#each settings.reasoning_efforts as effort}<option value={effort}>{effort}</option>{/each}
              </select>
            </label>
          </div>
          <details class="model-settings-advanced" bind:open={advancedOpen}>
            <summary use:hint={'Most people can leave these as they are.'}>Per-role models and limits <span class="optional">optional</span></summary>
            <p class="model-settings-help">Give an analysis role its own deployment or reasoning effort. Blank uses the analysis
              deployment and its reasoning effort.</p>
            {#each ROLES as role}
              <div class="model-settings-pair">
                <label>{role.label} deployment
                  <input bind:value={roles[role.id].model} data-field="{role.id}_model" autocomplete="off" spellcheck="false"
                         placeholder="Same as analysis" aria-invalid={errorField === `${role.id}_model`}
                         aria-describedby="{role.id}-hint"/>
                  <small id="{role.id}-hint">{role.hint}</small>
                </label>
                <label>{role.short} reasoning
                  <select use:hint={'How much this role thinks before it answers.'} bind:value={roles[role.id].effort} data-field="{role.id}_reasoning_effort"
                          aria-invalid={errorField === `${role.id}_reasoning_effort`}>
                    <option value="">Same as analysis</option>
                    {#each settings.reasoning_efforts as effort}<option value={effort}>{effort}</option>{/each}
                  </select>
                </label>
              </div>
            {/each}
            <div class="model-settings-pair">
              <label>Request timeout <span class="optional">seconds</span>
                <input type="number" inputmode="numeric" step="1" bind:value={timeoutSeconds} data-field="model_timeout_seconds"
                       aria-invalid={errorField === 'model_timeout_seconds'} aria-describedby="limits-hint"/>
              </label>
              <label>Retries
                <input type="number" inputmode="numeric" step="1" bind:value={maxRetries} data-field="model_max_retries"
                       aria-invalid={errorField === 'model_max_retries'} aria-describedby="limits-hint"/>
              </label>
            </div>
            <small id="limits-hint">For each model request: 10 to 1,800 seconds, and 0 to 10 retries after rate limits or
              temporary server errors.</small>
          </details>
          <fieldset class="model-settings-auth">
            <legend>Sign-in</legend>
            <label class="choice" use:hint={'Sign in with the key from your Azure resource.'}><input type="radio" bind:group={authentication} value="api_key"/> API key</label>
            <label class="choice" use:hint={'Use the account you are signed in to with the Azure CLI on this computer. No key is needed.'}><input type="radio" bind:group={authentication} value="azure_identity"/> Microsoft Entra (Azure CLI sign-in)</label>
          </fieldset>
          {#if authentication === 'api_key'}
            <label>API key
              <input type="password" bind:value={apiKey} data-field="foundry_api_key" autocomplete="new-password" spellcheck="false"
                     placeholder={settings.foundry_api_key_set ? 'Saved key — leave blank to keep it' : 'Paste the resource key'}
                     aria-invalid={errorField === 'foundry_api_key'} aria-describedby="key-hint"/>
              <small id="key-hint">{settings.foundry_api_key_set ? 'A key is saved. It is never shown; enter a new one to replace it.' : 'No key is saved.'}</small>
            </label>
          {/if}
        {:else}
          <label>Ollama address
            <input type="url" use:hint={'Where Ollama is running. The default is this computer.'} bind:value={ollamaBaseUrl} data-field="ollama_base_url" autocomplete="off" spellcheck="false"
                   placeholder="http://127.0.0.1:11434" aria-invalid={errorField === 'ollama_base_url'}/>
          </label>
          <label>Model
            <input bind:value={ollamaModel} data-field="ollama_model" required autocomplete="off" spellcheck="false"
                   placeholder="qwen3:32b" aria-invalid={errorField === 'ollama_model'} aria-describedby="ollama-hint"/>
            <small id="ollama-hint">The model must already be pulled and support tool calling.</small>
          </label>
          <details class="model-settings-advanced" bind:open={advancedOpen}>
            <summary use:hint={'Most people can leave these as they are.'}>Per-role models and context <span class="optional">optional</span></summary>
            <p class="model-settings-help">Give an analysis role its own pulled model. Blank uses the model above.</p>
            {#each ROLES as role}
              <label>{role.label} model
                <input bind:value={roles[role.id].model} data-field="{role.id}_model" autocomplete="off" spellcheck="false"
                       placeholder="Same as model" aria-invalid={errorField === `${role.id}_model`}
                       aria-describedby="ollama-{role.id}-hint"/>
                <small id="ollama-{role.id}-hint">{role.hint}</small>
              </label>
            {/each}
            <label>Context window <span class="optional">tokens</span>
              <input type="number" inputmode="numeric" step="1024" bind:value={numCtx} data-field="ollama_num_ctx"
                     aria-invalid={errorField === 'ollama_num_ctx'} aria-describedby="num-ctx-hint"/>
              <small id="num-ctx-hint">4,096 to 262,144. Smaller windows cut off the analyst instructions; larger ones need more memory.</small>
            </label>
          </details>
        {/if}
      </fieldset>

      <div aria-live="polite">
        {#if error}<div class="error model-settings-error" role="alert" tabindex="-1">{error}</div>{/if}
        {#if notice && !error}<p class="model-settings-success" role="status">{notice}</p>{/if}
      </div>
      <p class="model-settings-help">{settings.persistence_detail}</p>
      <button class="primary" type="submit" use:hint={'Sends one short request to check the connection, then saves if it works.'} disabled={!editable || saving}>
        {#if saving}<span class="button-spinner" aria-hidden="true"></span>Testing {providerLabel}…{:else}Test & save{/if}
      </button>
    {/if}
  </form>
</dialog>

<style>
  .model-settings {
    width: min(560px, calc(100vw - 32px));
    max-height: calc(100vh - 48px);
    padding: 0;
    border: 1px solid var(--color-border-strong);
    border-radius: var(--radius-md);
    background: var(--color-surface-panel);
    color: var(--color-text-primary);
    overflow: auto;
  }

  .model-settings::backdrop {
    background: color-mix(in srgb, var(--color-canvas) 70%, transparent);
  }

  form {
    display: grid;
    gap: 12px;
    padding: 16px 20px;
  }

  header {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 16px;
  }

  h2 {
    margin: 2px 0 0;
    font-size: var(--text-lg, 20px);
  }

  fieldset {
    display: grid;
    gap: 10px;
    min-width: 0;
    margin: 0;
    padding: 0;
    border: 0;
  }

  label, legend {
    display: block;
    font: 600 var(--text-sm) var(--font-sans);
    color: var(--color-text-secondary);
  }

  input:not([type="radio"]), select {
    display: block;
    width: 100%;
    margin-top: 4px;
    background: var(--color-surface-input);
    border: 1px solid var(--color-border-control);
    color: var(--color-text-primary);
    border-radius: var(--radius-md);
    min-height: 40px;
    padding: 9px 12px;
    font: var(--text-md) var(--font-sans);
    letter-spacing: normal;
    text-transform: none;
  }

  input[aria-invalid="true"], select[aria-invalid="true"] {
    border-color: var(--color-status-danger-border);
  }

  input:disabled, select:disabled {
    opacity: .6;
  }

  small, .optional {
    display: block;
    margin-top: 6px;
    font: var(--text-sm) var(--font-sans);
    color: var(--muted);
    letter-spacing: normal;
    text-transform: none;
  }

  .optional {
    display: inline;
    margin: 0 0 0 4px;
  }

  .model-settings-pair {
    display: grid;
    grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr);
    gap: 14px;
  }

  .model-settings-advanced {
    display: grid;
    gap: 14px;
    padding-top: 14px;
    border-top: 1px solid var(--color-border-strong);
  }

  .model-settings-advanced:not([open]) {
    gap: 0;
  }

  .model-settings-advanced summary {
    width: fit-content;
    cursor: pointer;
    font: 600 var(--text-sm) var(--font-sans);
    color: var(--color-text-secondary);
  }

  .model-settings-auth {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 20px;
  }

  .model-settings-auth legend {
    margin-bottom: 8px;
  }

  .choice {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font: var(--text-sm) var(--font-sans);
    color: var(--color-text-primary);
    text-transform: none;
    letter-spacing: normal;
    cursor: pointer;
  }

  .model-settings-help, .model-settings-note {
    margin: 0;
    font-size: var(--text-sm);
    color: var(--muted);
    line-height: 1.5;
  }

  .model-settings-note {
    padding: 12px 14px;
    border: 1px solid var(--color-border-strong);
    border-radius: var(--radius-md);
    color: var(--color-text-secondary);
  }

  .model-settings-error {
    margin: 0;
  }

  .model-settings-success {
    margin: 0;
    color: var(--mint);
    font-size: var(--text-sm);
  }

  .primary {
    margin-top: 0;
  }

  .primary:disabled {
    opacity: .5;
    cursor: not-allowed;
  }

  @media (max-width: 520px) {
    .model-settings-pair {
      grid-template-columns: 1fr;
    }
  }
</style>
