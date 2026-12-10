/**
 * A rejected dynamic import, as reported by each engine. Matched on the
 * message because there is no error type to check: the browsers throw a
 * plain `TypeError`.
 */
export function isChunkLoadError(error: Error): boolean {
    const text = `${error.name}: ${error.message}`
    return (
        /dynamically imported module/i.test(text)
        || /Loading chunk \d+ failed/i.test(text)
        || /Importing a module script failed/i.test(text)
        || /ChunkLoadError/i.test(text)
    )
}
