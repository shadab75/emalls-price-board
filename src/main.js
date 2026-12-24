import { product } from "./offers.js";
import { cheapest, formatToman, priceSpread } from "./prices.js";

const best = cheapest(product.offers);
document.querySelector("#product").textContent = product.name;

const list = document.querySelector("#offers");
for (const offer of [...product.offers].sort((a, b) => a.price - b.price)) {
  const item = document.createElement("li");
  item.textContent = `${offer.shop}: ${formatToman(offer.price)}`;
  if (offer === best) {
    item.classList.add("best");
  }
  list.append(item);
}

document.querySelector("#spread").textContent = `Price spread: ${formatToman(priceSpread(product.offers))}`;
