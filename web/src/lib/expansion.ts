/**
 * Whether a collapsible item is open.
 *
 * `userChoice` is null until the user toggles the item. Until then the item
 * follows `forced` (for example, the entry a link points at). Once the user
 * has toggled it, their choice wins, whatever `forced` becomes.
 */
export function resolveExpanded(userChoice: boolean | null, forced: boolean): boolean {
  return userChoice ?? forced
}

/** The choice to record when the user toggles an item that is currently `expanded`. */
export function toggledChoice(expanded: boolean): boolean {
  return !expanded
}
