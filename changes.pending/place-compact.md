### Lint

- New rule PROX-PLANE-HOME: a part connected only to power and ground planes (an LED with its resistor, a pull
  resistor, a test point) more than 10 mm from an IC pin on one of its nets.
- New rule PLACE-SPREAD: the hull of the free parts is more than twice the area of their courtyards.

### Placer

- A part held only by plane nets now starts beside its IC instead of at the board centre.
