import { ref } from 'vue'

// The one enlarged image of the panel (ADR 0053): a thumbnail anywhere sets it,
// ImageLightbox.vue (mounted once in App.vue) shows it over everything.
export const lightbox = ref(null) // { src, title } while open

export function showImage(src, title = '') {
  if (src) lightbox.value = { src, title }
}

export function closeImage() {
  lightbox.value = null
}
