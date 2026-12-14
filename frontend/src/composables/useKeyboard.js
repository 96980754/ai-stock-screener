import { ref, onMounted, onUnmounted } from 'vue'

/**
 * Keyboard navigation composable.
 * ↑ / ↓ → switch stock in list
 * 1~5   → switch strategy tag filter
 * f     → toggle favorite on current stock
 */
export function useKeyboard({ onPrev, onNext, onTagSwitch, onToggleFavorite }) {
  const tagMap = { '1': 'ALL', '2': 'DIV_BOTTOM', '3': 'N_PULLBACK', '4': 'BREAKOUT', '5': 'LEADER_BYPASS' }

  function handler(e) {
    // Skip when user is typing in input/textarea
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return

    if (e.key === 'ArrowUp' || e.key === 'k') {
      e.preventDefault()
      onPrev?.()
    } else if (e.key === 'ArrowDown' || e.key === 'j') {
      e.preventDefault()
      onNext?.()
    } else if (tagMap[e.key]) {
      e.preventDefault()
      onTagSwitch?.(tagMap[e.key])
    } else if (e.key === 'f' || e.key === 'F') {
      e.preventDefault()
      onToggleFavorite?.()
    }
  }

  onMounted(() => window.addEventListener('keydown', handler))
  onUnmounted(() => window.removeEventListener('keydown', handler))
}
