import { ref } from 'vue'

// Whether a Tavily or Firecrawl key is saved; null until known. Without one the
// web tools run the built-in, key-free way (ADR 0037), which is a normal state:
// only the web-tools card in the system settings suggests adding a key, no
// other settings tab does (ADR 0046).
export const webKeyed = ref(null)

/** Record what a GET /settings answered (secrets come back masked, empty when unset). */
export function noteWebKeys(settings) {
  webKeyed.value = !!(settings?.tavily_api_key || settings?.firecrawl_api_key)
}
