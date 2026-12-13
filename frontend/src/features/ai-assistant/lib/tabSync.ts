/**
 * The assistant across the person's tabs (same origin): an answer started in one tab is followed
 * live in another showing the same conversation; a conversation deleted in one leaves the others;
 * the history, watches and saved questions refresh everywhere. A message never comes back to the
 * tab that sent it (`BroadcastChannel`), so nothing echoes.
 */

export type TabMessage =
    | { type: 'turn-started' | 'turn-finished'; conversationId: string; turnId: string }
    | { type: 'conversation-deleted'; conversationId: string }
    | { type: 'watches-changed' }
    | { type: 'saved-changed'; viewId: string }

const channel: BroadcastChannel | null = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('ai-assistant') : null

export function tellOtherTabs(message: TabMessage): void {
    try {
        channel?.postMessage(message)
    } catch { /* a closed channel: the other tabs catch up when they next read */ }
}

export function onOtherTabs(handle: (message: TabMessage) => void): () => void {
    if (!channel) return () => {}
    const listener = (e: MessageEvent) => {
        const m = e.data as TabMessage | null
        if (m && typeof m === 'object' && typeof m.type === 'string') handle(m)
    }
    channel.addEventListener('message', listener)
    return () => channel.removeEventListener('message', listener)
}
