<script lang="ts">
  import type { Snippet } from 'svelte'
  import Icon from './Icon.svelte'

  let { title, onclose, children }: { title: string; onclose: () => void; children: Snippet } = $props()
  const id = $props.id()

  // The browser keeps the focus inside and closes on Escape. It returns the focus only while the
  // dialog is still on the page, so return it here.
  function open(dialog: HTMLDialogElement) {
    const opener = document.activeElement
    dialog.showModal()
    return () => {
      dialog.close()
      if (opener instanceof HTMLElement) opener.focus()
    }
  }
</script>

<!-- A click on the backdrop has the dialog itself as its target. Escape does the same for the keyboard. -->
<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
<dialog
  {@attach open}
  aria-labelledby={id}
  onclose={(event) => event.target === event.currentTarget && onclose()}
  onclick={(event) => event.target === event.currentTarget && event.currentTarget.close()}
>
  <div class="body">
    <header>
      <h2 {id}>{title}</h2>
      <button class="button quiet icon" type="button" aria-label="Close" onclick={onclose}><Icon name="close" /></button>
    </header>
    {@render children()}
  </div>
</dialog>

<style>
  dialog {
    width: min(520px, calc(100vw - 32px));
    max-width: none;
    max-height: min(720px, calc(100dvh - 32px));
    padding: 0;
    border: 1px solid var(--line);
    border-radius: 14px;
    background: var(--surface);
    color: var(--text);
    box-shadow: var(--shadow);
    overflow-y: auto;
    overscroll-behavior: contain;
  }
  dialog::backdrop {
    background: rgb(0 0 0 / 0.55);
  }
  .body {
    display: grid;
    gap: 16px;
    padding: 8px 20px 20px;
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-right: -12px;
  }
  @media (max-width: 599px) {
    dialog {
      width: 100vw;
      max-height: 88dvh;
      margin: auto 0 0;
      border-width: 1px 0 0;
      border-radius: 16px 16px 0 0;
      animation: rise 0.22s cubic-bezier(0.2, 0.8, 0.2, 1);
    }
    .body {
      padding-bottom: calc(20px + env(safe-area-inset-bottom));
    }
  }
  @keyframes rise {
    from {
      transform: translateY(40%);
    }
  }
</style>
