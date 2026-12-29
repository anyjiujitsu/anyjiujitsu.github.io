/* Product archive: all data comes from the static cards. No network or cart. */
(() => {
  const dialog = document.getElementById('product-detail');
  const name = document.getElementById('detail-name');
  const price = document.getElementById('detail-price');
  const image = document.getElementById('detail-image');
  const size = document.getElementById('detail-size');
  const close = dialog.querySelector('.merch-detail-close');
  let opener = null;
  document.querySelectorAll('.merch-open').forEach(button => {
    button.addEventListener('click', () => {
      const card = button.closest('.merch-card');
      const photo = card.querySelector('.merch-image');
      name.textContent = card.querySelector('.merch-name').textContent;
      price.textContent = card.querySelector('.merch-price').textContent;
      image.src = photo.src;
      image.alt = photo.alt;
      size.selectedIndex = 0;
      opener = button;
      dialog.showModal();
      dialog.scrollTop = 0;
      document.body.classList.add('merch-modal-open');
    });
  });
  close.addEventListener('click', () => dialog.close());
  // Close only on the actual backdrop, not clicks inside the panel.
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });
  dialog.addEventListener('close', () => {
    document.body.classList.remove('merch-modal-open');
    if (opener) opener.focus({preventScroll:true});
  });
})();
