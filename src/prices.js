export function formatToman(amount) {
  return `${amount.toLocaleString("en-US")} toman`;
}

export function cheapest(offers) {
  if (offers.length === 0) {
    return null;
  }
  return offers.reduce((best, offer) => (offer.price < best.price ? offer : best));
}

export function priceSpread(offers) {
  if (offers.length < 2) {
    return 0;
  }
  const prices = offers.map((offer) => offer.price);
  return Math.max(...prices) - Math.min(...prices);
}
