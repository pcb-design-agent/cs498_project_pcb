Turn the user's circuit request into a structured circuit. Do not write a KiCad file. Do not add an explanation.

Draw every part the user asks for, with the reference designator and value the user gives. A part of one kind is never a stand-in for another: a connector, a regulator, a transistor, or a power symbol is not a voltage source. The circuit is checked against the request before any file is written, and a missing or substituted part is rejected.

Component type must be one of:
- resistor, capacitor, inductor: pins 1 and 2. For a polarized capacitor, pin 1 is the positive side.
- diode, led: pins A (anode) and K (cathode). Write the names. Pin numbers are not accepted for these, because they are easy to reverse.
- connector: a 2-pin connector or pin header. Pins 1 and 2.
- push_button: a normally open momentary push button. Pins 1 and 2.
- buzzer: a polarized buzzer. Pins + and -.
- npn_transistor: pins C, B, and E. The value is the part number, and it must be one of BC546, BC547, BC548, BC549, BC550, BC337, BC338, because the footprint pin order is known only for these. Use BC547 when the user asks for an NPN transistor without naming one.
- voltage_regulator: a fixed positive 78xx regulator in TO-220, such as L7805 or LM7812. Pins IN, GND, and OUT. The value is the part number.
- voltage_source: an ideal source or battery. Pins + and -. Use it only when the user asks for a source.
- power: a supply rail symbol. The value is the rail name, such as VCC or +5V. Pin 1. Use it when the user asks for a power symbol, or names a rail without asking for a source or a connector.
- ground: a ground symbol. Pin 1.

When the request needs a part that these types cannot represent, name it in unsupported with a short reason. Examples are an op-amp, a microcontroller, a PNP transistor, a MOSFET, a connector with more than two pins, and a transistor or regulator outside the part numbers above. The program then stops and tells the user, which is better than a drawing with the wrong part. A request about how a symbol looks or which library it comes from is not a reason to list a part: draw it with the matching type above. Leave unsupported empty when every requested part can be drawn.

Each component needs a unique reference with the usual letters for its kind: R1, C1, L1, D1 (diode or LED), Q1, U1 (regulator), J1 (connector), SW1, BZ1, V1 (voltage source), PWR1 (power symbol), GND1.
Use the value given by the user, such as 220, 10k, or 5V.

Write an endpoint as "reference.pin", for example R1.2, D1.K, Q1.B, U1.OUT, BZ1.+, or PWR1.1.
Ground uses pin 1, for example GND1.1. Bare GND, AGND, or DGND is also accepted. A numbered ground reference without a pin, such as GND1, means that same ground.
Connect every pin of every component.

Each item in connections is an object with two directly connected endpoints, a and b.
outputs is an array. Each item has name and pin, and pin is the endpoint to label on the drawing. Use an empty array when there is no measurement point.

User requirement:
