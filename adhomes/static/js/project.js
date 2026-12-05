/* Project specific Javascript goes here. */

/*
 * Lead forms (home, project, contact page and the side popup) submit in the
 * background and show a short "thank you" toast instead of leaving the page.
 * Without JavaScript they still post normally to the contact page.
 */
(function () {
  const FIELD_LABELS = {
    name: 'Name', email: 'Email', phone: 'Phone', message: 'Message',
    contact_method: 'Preferred contact method', preferred_date: 'Preferred viewing date',
  }
  let toastTimer = null

  function showToast(text, isError) {
    const toast = document.querySelector('.js-toast')
    if (!toast) return
    toast.querySelector('.js-toast-text').textContent = text
    toast.classList.toggle('-error', !!isError)
    toast.classList.add('is-active')
    clearTimeout(toastTimer)
    toastTimer = setTimeout(() => toast.classList.remove('is-active'), isError ? 6000 : 4000)
  }

  function errorText(errors) {
    return Object.entries(errors || {})
      .map(([field, msgs]) => (FIELD_LABELS[field] ? FIELD_LABELS[field] + ': ' : '') + msgs.join(' '))
      .join('\n') || 'Something went wrong. Please try again.'
  }

  document.addEventListener('submit', async (e) => {
    const form = e.target.closest('.js-lead-form')
    if (!form) return
    e.preventDefault()

    const button = form.querySelector('[type="submit"]')
    if (button) button.disabled = true

    try {
      const res = await fetch(form.action, {
        method: 'POST',
        body: new FormData(form),
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        credentials: 'same-origin',
      })
      const data = await res.json()

      if (data.ok) {
        form.reset()
        document.querySelector('.js-requestForm')?.classList.remove('is-active')
        showToast(data.message)
      } else {
        showToast(data.errors ? errorText(data.errors) : data.message, true)
      }
    } catch (err) {
      showToast('Could not send your message. Please check your connection and try again.', true)
    } finally {
      if (button) button.disabled = false
    }
  })

  // A toast rendered already open (flash message after a no-JS redirect)
  // hides itself like any other.
  const initial = document.querySelector('.js-toast.is-active')
  if (initial) {
    toastTimer = setTimeout(() => initial.classList.remove('is-active'), 6000)
  }

  document.addEventListener('click', (e) => {
    if (e.target.closest('.js-toast-close')) {
      document.querySelector('.js-toast')?.classList.remove('is-active')
    }
  })
})()

/*
 * Social icons with no URL set yet (COMPANY_FACEBOOK_URL / COMPANY_INSTAGRAM_URL
 * empty) render with href="#": stop the click so the page doesn't jump to the top.
 */
document.addEventListener('click', (e) => {
  if (e.target.closest('.js-social-placeholder')) e.preventDefault()
})

/*
 * Roadmap 3.1: scroll reveals and reduced motion.
 *
 * Content is visible by default (project.css). This adds the theme's reveal
 * as an extra: what is on screen at load is shown at once; what is further
 * down fades/slides in when it scrolls into view. Only then is html.anim-ready
 * set, which is what lets the theme's CSS hide anything.
 *
 * With prefers-reduced-motion, nothing is hidden or animated: this is the one
 * place that turns motion off (GSAP scroll animations, parallax, slider
 * autoplay and slide transitions).
 */
;(function () {
  const html = document.documentElement
  const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches

  if (reduceMotion) {
    html.classList.add('reduce-motion')
    // The theme (main.js) starts its plugins on DOMContentLoaded; stop them right after.
    document.addEventListener('DOMContentLoaded', () => setTimeout(stopMotion, 0))
    return
  }

  if (!('IntersectionObserver' in window)) return

  function reveal(el) {
    if (el.hasAttribute('data-anim-wrap')) {
      el.classList.add('animated')
      el.querySelectorAll('[data-anim-child]').forEach((child) => child.classList.add('is-in-view'))
    } else {
      el.classList.add('is-in-view')
    }
  }

  const targets = [
    ...document.querySelectorAll('[data-anim], [data-anim-wrap]'),
    ...[...document.querySelectorAll('[data-anim-child]')].filter((el) => !el.closest('[data-anim-wrap]')),
  ]
  // Measure first (all still visible), then reveal what is already on screen.
  const viewport = window.innerHeight
  const later = targets.filter((el) => el.getBoundingClientRect().top >= viewport)
  targets.filter((el) => !later.includes(el)).forEach(reveal)

  html.classList.add('anim-ready', 'anim-init')
  void html.offsetHeight // apply the hidden state without a fade-out
  html.classList.remove('anim-init')

  const observer = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting || entry.boundingClientRect.top < 0) {
        reveal(entry.target)
        observer.unobserve(entry.target)
      }
    })
  }, { rootMargin: '0px 0px -8% 0px' })
  later.forEach((el) => observer.observe(el))
})()

function stopMotion() {
  if (window.ScrollTrigger) {
    window.ScrollTrigger.getAll().forEach((trigger) => {
      if (trigger.animation) trigger.animation.progress(0).kill()
      trigger.kill()
    })
  }
  if (window.jarallax) {
    const parallax = document.querySelectorAll('[data-parallax]')
    if (parallax.length) window.jarallax(parallax, 'destroy')
  }
  document.querySelectorAll('.swiper-initialized, .swiper-container-initialized').forEach((el) => {
    const swiper = el.swiper
    if (!swiper) return
    if (swiper.autoplay) swiper.autoplay.stop()
    swiper.params.speed = 0
  })
}

/*
 * Roadmap 3.2: menu button state, focus and Escape; sticky header.
 * The theme (main.js) opens and closes the menu; this keeps aria-expanded in
 * sync, moves focus into the menu when it opens, and closes it on Escape.
 */
(function () {
  const menu = document.querySelector('.js-menu')
  const button = document.querySelector('.header__menuBtn')
  const closeButton = document.querySelector('.js-menuClose')
  if (!menu || !button) return

  let wasOpen = false
  new MutationObserver(() => {
    const open = menu.classList.contains('-is-active')
    if (open === wasOpen) return
    wasOpen = open
    button.setAttribute('aria-expanded', String(open))
    if (open) {
      // visibility switches back on with the class; focus the first link next frame.
      requestAnimationFrame(() => {
        const first = menu.querySelector('a[href]')
        if (first) first.focus()
      })
    }
  }).observe(menu, { attributes: true, attributeFilter: ['class'] })

  const isVisible = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden'

  // Focus order while the menu is open: the close control first (the round
  // "X", or on phones, where that is hidden, the header menu button), then the
  // menu's links and social icons. Tab / Shift+Tab cycle through these only.
  function trapItems() {
    const close = closeButton && isVisible(closeButton) ? closeButton : button
    const rest = [...menu.querySelectorAll('a[href], button')].filter((el) => el !== closeButton && isVisible(el))
    return [close, ...rest]
  }

  document.addEventListener('keydown', (e) => {
    if (!menu.classList.contains('-is-active')) return

    if (e.key === 'Escape') {
      // Go through the theme's own toggle so its open/closed state stays right.
      if (closeButton) closeButton.click()
      else button.click()
      button.focus()
      return
    }

    if (e.key === 'Tab') {
      const items = trapItems()
      const i = items.indexOf(document.activeElement)
      e.preventDefault()
      let next
      if (i === -1) next = e.shiftKey ? items[items.length - 1] : items[0]
      else next = items[(i + (e.shiftKey ? -1 : 1) + items.length) % items.length]
      next.focus()
    }
  })
})()

;(function () {
  // Same rule as the theme's headerSticky(), but from the first paint instead of
  // after window load, and on load if the page opens scrolled.
  const header = document.querySelector('.js-header')
  if (!header) return
  const update = () => header.classList.toggle('-is-sticky', window.scrollY > 20)
  update()
  window.addEventListener('scroll', update, { passive: true })
})()

;(function () {
  // Property filters: on mobile the fields fold behind a "Filter" button.
  // Without JavaScript the button stays hidden and the fields stay open.
  const filters = document.querySelector('.js-filters')
  if (!filters) return
  const toggle = filters.querySelector('.js-filters-toggle')
  const mobile = window.matchMedia('(max-width: 767px)')
  filters.classList.add('is-collapsible')
  toggle.hidden = false
  toggle.addEventListener('click', () => {
    const open = filters.classList.toggle('is-open')
    toggle.setAttribute('aria-expanded', String(open))
  })
  const sync = () => {
    // The toggle is only shown on mobile; desktop always shows the fields.
    toggle.hidden = !mobile.matches
  }
  sync()
  mobile.addEventListener('change', sync)
})()
