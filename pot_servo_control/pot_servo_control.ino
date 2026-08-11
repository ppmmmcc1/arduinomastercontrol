/* =============================================================================
   pot_servo_control  -  master servo controller

   Up to 8 potentiometers driving up to 8 servos. Each pot turns its own servo.
   Everything is configured live from the PC app (arduino app.py): which analog
   pin each pot is on, which digital pin each servo is on, the soft angle limits,
   and how many channels exist at all. Nothing is hardcoded except the maximum.

   Board: Arduino Uno or Nano (ATmega328P).

   The config is saved in EEPROM when you press "Save to Arduino", so the board
   comes back up with the same setup even with no PC attached.

   ---------------------------------------------------------------------------
   WIRING

     Pots   -> any analog pin, A0 to A5   (A6/A7 also work on a NANO only)
     Servos -> any digital pin, D2 to D13

   D0 and D1 are deliberately not offered: they are the USB serial RX/TX lines,
   and a servo on either kills communication with the PC.

   Each pot's outer legs go to 5V and GND - either way round. If a servo runs
   backwards, swap that pot's two outer wires.

   ---------------------------------------------------------------------------
   *** POWER: DO NOT RUN THE SERVOS OFF THE ARDUINO'S 5V PIN ***

   An MG90S pulls around 700mA stalled. Four of them stall together the first
   moment the arm hits the table. The onboard regulator cannot supply that, so
   the 5V rail collapses, the ATmega328P browns out, and the board RESETS
   mid-move. It looks like a random crash or a bad USB cable, and it will waste
   your afternoon.

   Use a separate 5V supply (2A+ USB charger / BEC / 4x AA) for the servos' red
   wires, and connect its GROUND to the Arduino's GND. That shared ground is not
   optional - without it the servos have no reference for the signal pulses and
   twitch at random. Only the orange signal wires go to the Arduino.

   ---------------------------------------------------------------------------
   SERIAL PROTOCOL  (115200 baud - NOT 9600, see the note at the bottom)

   Arduino -> PC:

       N:4                                   how many channels exist
       A:0,V:90,L:0,H:180,E:1,P:0,S:3        one line per channel, ~every 60ms
       |   |    |   |     |   |   |
       |   |    |   |     |   |   +-- S : servo pin, 2-13
       |   |    |   |     |   +------ P : pot pin, 0-7 (means A0-A7)
       |   |    |   |     +---------- E : 1 = attached, 0 = detached/limp
       |   |    |   +---------------- H : max angle limit
       |   |    +-------------------- L : min angle limit
       |   +------------------------- V : current angle, after limits
       +----------------------------- A : channel number

   PC -> Arduino, one command per line:

       ?                     send N: and a line for every channel, now
       C2:1,6,0,180          configure channel 2 = pot A1, servo D6, limits 0-180
                             (ch == current count appends a new channel)
       D2                    delete channel 2, shifting 3,4,... down into its place
       N:3                   shrink to 3 channels (detaches the ones removed)
       L2:30                 channel 2 minimum angle = 30
       H2:150                channel 2 maximum angle = 150
       R2  /  R              reset limits on channel 2 / on all channels
       E2:0  /  E2:1         detach / re-attach channel 2
       S                     save the whole config to EEPROM

   Anything it does not understand comes back as  ERR:<reason>  so the app can
   show you why, instead of silently doing nothing.
   ============================================================================= */

#include <Servo.h>
#include <EEPROM.h>

const uint8_t MAX_CH      = 8;
const uint8_t MIN_SERVO_PIN = 2;    // D0/D1 are serial - never offer them
const uint8_t MAX_SERVO_PIN = 13;
const uint8_t MAX_POT_PIN   = 7;    // A6/A7 exist on the Nano only

/* The pot pin is stored as an analog CHANNEL number (0 = A0), not as the
   Arduino pin constant. A0 is 14 on an Uno and analogRead() accepts either, but
   storing the small number keeps it to one byte in EEPROM and makes the serial
   protocol readable. */
struct Channel {
  uint8_t potPin;
  uint8_t servoPin;
  uint8_t limitLo;
  uint8_t limitHi;
  uint8_t angle;
  bool    enabled;
  float   filtered;   // smoothed ADC reading
};

Channel ch[MAX_CH];
Servo   servos[MAX_CH];
uint8_t channelCount = 0;

/* A 10-bit ADC on a cheap pot is noisy - the last couple of bits flicker even
   when nothing is touching it. Fed straight to a servo that becomes a permanent
   twitch, and a twitching servo slowly cooks itself. Two defences:

   SMOOTHING - exponential moving average. Lower = smoother but laggier.
   DEADBAND  - ignore output changes below this many degrees, so a reading
               sitting between two angles doesn't rattle between them forever. */
const float SMOOTHING = 0.15f;
const int   DEADBAND  = 1;

const unsigned long REPORT_MS = 60;
unsigned long lastReport = 0;

char cmdBuf[32];
uint8_t cmdLen = 0;

// EEPROM: magic + version, so a board flashed with something else previously
// doesn't have its old bytes read as a servo config and start driving pins.
const int     EE_ADDR    = 0;
const uint8_t EE_MAGIC   = 0x5A;
const uint8_t EE_VERSION = 2;


// ---------------------------------------------------------------- setup / loop

void setup() {
  Serial.begin(115200);

  if (!loadFromEeprom()) defaultConfig();

  for (uint8_t i = 0; i < channelCount; i++) startChannel(i);

  delay(300);         // let the servos all arrive before we start reporting
  reportAll();
}


void loop() {
  readCommands();

  for (uint8_t i = 0; i < channelCount; i++) {
    ch[i].filtered += SMOOTHING * (analogRead(ch[i].potPin) - ch[i].filtered);

    int target = potToAngle(i);
    if (abs(target - (int)ch[i].angle) >= DEADBAND) {
      ch[i].angle = target;
      if (ch[i].enabled) servos[i].write(ch[i].angle);
    }
  }

  if (millis() - lastReport >= REPORT_MS) {
    lastReport = millis();
    reportAll();
  }
}


// ------------------------------------------------------------------- channels

void defaultConfig() {
  channelCount = 4;
  const uint8_t defPot[4]   = { 0, 1, 2, 3 };     // A0 A1 A2 A3
  const uint8_t defServo[4] = { 3, 5, 6, 9 };     // D3 D5 D6 D9

  for (uint8_t i = 0; i < 4; i++) {
    ch[i].potPin   = defPot[i];
    ch[i].servoPin = defServo[i];
    ch[i].limitLo  = 0;
    ch[i].limitHi  = 180;
    ch[i].enabled  = true;
  }
}


/* Seed the filter with a real reading BEFORE attaching, so the servo doesn't
   lurch from wherever the uninitialised value was to the pot's actual position
   the instant it powers up. On a geared arm that lurch is what strips teeth. */
void startChannel(uint8_t i) {
  ch[i].filtered = analogRead(ch[i].potPin);
  ch[i].angle    = potToAngle(i);
  if (ch[i].enabled) {
    servos[i].attach(ch[i].servoPin);
    servos[i].write(ch[i].angle);
  }
}


/* Pot position -> angle, clamped to this channel's soft limits.

   The clamp is on the OUTPUT, not the input: the pot still sweeps its full
   travel, you just cannot push the servo past the limit. Turning the pot
   further simply does nothing, which is what you want when the limit exists
   because the gripper would otherwise crush itself. */
int potToAngle(uint8_t i) {
  int a = map((int)ch[i].filtered, 0, 1023, 0, 180);
  return constrain(a, ch[i].limitLo, ch[i].limitHi);
}


// ------------------------------------------------------------------ reporting

void reportAll() {
  Serial.print(F("N:"));
  Serial.println(channelCount);
  for (uint8_t i = 0; i < channelCount; i++) report(i);
}


void report(uint8_t i) {
  Serial.print(F("A:"));  Serial.print(i);
  Serial.print(F(",V:")); Serial.print(ch[i].angle);
  Serial.print(F(",L:")); Serial.print(ch[i].limitLo);
  Serial.print(F(",H:")); Serial.print(ch[i].limitHi);
  Serial.print(F(",E:")); Serial.print(ch[i].enabled ? 1 : 0);
  Serial.print(F(",P:")); Serial.print(ch[i].potPin);
  Serial.print(F(",S:")); Serial.println(ch[i].servoPin);
}


// ------------------------------------------------------------------- commands

void readCommands() {
  while (Serial.available()) {
    char c = Serial.read();

    if (c == '\n' || c == '\r') {
      if (cmdLen > 0) {
        cmdBuf[cmdLen] = '\0';
        handleCommand(cmdBuf);
        cmdLen = 0;
      }
    } else if (cmdLen < sizeof(cmdBuf) - 1) {
      cmdBuf[cmdLen++] = c;
    } else {
      // Longer than the buffer. Drop the whole line rather than acting on half a
      // command - a truncated "H2:150" would otherwise arrive as "H2:15".
      cmdLen = 0;
      Serial.println(F("ERR:command too long"));
    }
  }
}


void handleCommand(char *cmd) {
  char kind = cmd[0];

  if (kind == '?') { reportAll(); return; }

  if (kind == 'S' && cmd[1] == '\0') {
    saveToEeprom();
    Serial.println(F("OK:saved"));
    return;
  }

  if (kind == 'R' && cmd[1] == '\0') {              // reset every channel
    for (uint8_t i = 0; i < channelCount; i++) { ch[i].limitLo = 0; ch[i].limitHi = 180; }
    reportAll();
    return;
  }

  if (kind == 'N') {                                // set channel count (shrink)
    if (cmd[1] != ':') { Serial.println(F("ERR:expected ':'")); return; }
    int n = atoi(cmd + 2);
    if (n < 0 || n > MAX_CH)      { Serial.println(F("ERR:count out of range")); return; }
    if (n > channelCount)         { Serial.println(F("ERR:use C to add channels")); return; }
    for (uint8_t i = n; i < channelCount; i++) {
      if (ch[i].enabled) servos[i].detach();
    }
    channelCount = n;
    reportAll();
    return;
  }

  if (kind == 'C') {                                // configure / append
    // Check the channel digit BEFORE looking at cmd[2]. On a bare "C" the digit
    // slot holds the terminator, and reading past it would pick up leftover
    // bytes from whatever longer command came through the buffer previously.
    if (cmd[1] < '0' || cmd[1] > '0' + MAX_CH - 1) { Serial.println(F("ERR:bad channel")); return; }
    if (cmd[2] != ':') { Serial.println(F("ERR:expected ':'")); return; }
    uint8_t i = cmd[1] - '0';
    // i can only be 0..MAX_CH-1 here, so appending past MAX_CH is unreachable:
    // at MAX_CH channels every legal index is an existing one, i.e. a rewrite.
    if (i > channelCount) { Serial.println(F("ERR:channel gap")); return; }

    int pot = -1, servoPin = -1, lo = 0, hi = 180;
    if (!parseFour(cmd + 3, &pot, &servoPin, &lo, &hi)) {
      Serial.println(F("ERR:need pot,servo,min,max"));
      return;
    }
    if (pot < 0 || pot > MAX_POT_PIN)                       { Serial.println(F("ERR:bad pot pin")); return; }
    if (servoPin < MIN_SERVO_PIN || servoPin > MAX_SERVO_PIN) { Serial.println(F("ERR:servo pin must be D2-D13")); return; }
    if (lo < 0 || hi > 180 || lo >= hi)                     { Serial.println(F("ERR:bad limits")); return; }

    // No two channels may share a pin. Without this check the second servo on a
    // pin silently steals it from the first, and you chase a "dead servo" that
    // is actually fine.
    for (uint8_t j = 0; j < channelCount; j++) {
      if (j == i) continue;
      if (ch[j].potPin   == pot)      { Serial.println(F("ERR:pot pin already used")); return; }
      if (ch[j].servoPin == servoPin) { Serial.println(F("ERR:servo pin already used")); return; }
    }

    bool isNew = (i == channelCount);
    if (!isNew && ch[i].enabled) servos[i].detach();   // releasing the old pin

    ch[i].potPin   = pot;
    ch[i].servoPin = servoPin;
    ch[i].limitLo  = lo;
    ch[i].limitHi  = hi;
    if (isNew) { ch[i].enabled = true; channelCount++; }

    startChannel(i);
    reportAll();
    return;
  }

  // Everything below is a per-channel command against an EXISTING channel.
  if (cmd[1] < '0' || cmd[1] > '9') { Serial.println(F("ERR:bad channel")); return; }
  uint8_t i = cmd[1] - '0';
  if (i >= channelCount) { Serial.println(F("ERR:no such channel")); return; }

  if (kind == 'R' && cmd[2] == '\0') {              // reset one channel
    ch[i].limitLo = 0;
    ch[i].limitHi = 180;
    report(i);
    return;
  }

  /* Delete a channel, shifting the ones above it down.

     The shift HAS to happen here rather than in the app. If the app tried it by
     rewriting channel 2 with channel 3's pins, channel 3 would still be holding
     those pins and the duplicate-pin check below would rightly reject it. Doing
     it in one operation means the pins are never double-booked, not even for an
     instant. */
  if (kind == 'D' && cmd[2] == '\0') {
    for (uint8_t j = i; j < channelCount; j++) {
      if (ch[j].enabled) servos[j].detach();
    }
    for (uint8_t j = i; j + 1 < channelCount; j++) ch[j] = ch[j + 1];
    channelCount--;
    for (uint8_t j = i; j < channelCount; j++) startChannel(j);
    reportAll();
    return;
  }

  if (cmd[2] != ':') { Serial.println(F("ERR:expected ':'")); return; }
  int value = atoi(cmd + 3);

  switch (kind) {
    case 'L':
      // Refuse rather than silently swapping. A min above the max is a typo, and
      // quietly "fixing" it leaves the arm with limits nobody asked for.
      if (value < 0 || value > 180)     { Serial.println(F("ERR:min out of 0-180")); return; }
      if (value >= ch[i].limitHi)       { Serial.println(F("ERR:min must be below max")); return; }
      ch[i].limitLo = value;
      break;

    case 'H':
      if (value < 0 || value > 180)     { Serial.println(F("ERR:max out of 0-180")); return; }
      if (value <= ch[i].limitLo)       { Serial.println(F("ERR:max must be above min")); return; }
      ch[i].limitHi = value;
      break;

    case 'E':
      if (value) {
        if (!ch[i].enabled) {
          ch[i].enabled = true;
          servos[i].attach(ch[i].servoPin);
          servos[i].write(ch[i].angle);
        }
      } else {
        if (ch[i].enabled) {
          servos[i].detach();      // stops the pulse train; the servo goes limp
          ch[i].enabled = false;
        }
      }
      break;

    default:
      Serial.println(F("ERR:unknown command"));
      return;
  }

  report(i);   // confirm the change straight away
}


/* Parse "a,b,c,d" into four ints. Returns false if any are missing, so a
   truncated command is rejected instead of half-applied. */
bool parseFour(char *s, int *a, int *b, int *c, int *d) {
  int *out[4] = { a, b, c, d };
  for (uint8_t n = 0; n < 4; n++) {
    if (*s == '\0') return false;
    char *end;
    long v = strtol(s, &end, 10);
    if (end == s) return false;
    *out[n] = (int)v;
    s = end;
    if (n < 3) {
      if (*s != ',') return false;
      s++;
    }
  }
  return true;
}


// --------------------------------------------------------------------- EEPROM

void saveToEeprom() {
  int a = EE_ADDR;
  EEPROM.update(a++, EE_MAGIC);
  EEPROM.update(a++, EE_VERSION);
  EEPROM.update(a++, channelCount);
  for (uint8_t i = 0; i < channelCount; i++) {
    EEPROM.update(a++, ch[i].potPin);
    EEPROM.update(a++, ch[i].servoPin);
    EEPROM.update(a++, ch[i].limitLo);
    EEPROM.update(a++, ch[i].limitHi);
  }
}


/* Returns false if the EEPROM holds nothing we wrote, or holds something that
   fails the same validation a serial command would face. Trusting stored bytes
   less than live ones is deliberate: a half-finished write or a board that
   previously ran another sketch would otherwise attach servos to arbitrary
   pins at power-up, with no PC connected to see it happen. */
bool loadFromEeprom() {
  int a = EE_ADDR;
  if (EEPROM.read(a++) != EE_MAGIC)   return false;
  if (EEPROM.read(a++) != EE_VERSION) return false;

  uint8_t count = EEPROM.read(a++);
  if (count > MAX_CH) return false;

  // A saved count of zero is a real answer, not a missing one: you deleted every
  // servo and saved that. Falling back to the 4-channel default here would
  // attach servos to D3/D5/D6/D9 at power-up that you had explicitly removed,
  // and they would jump to their pot positions with nobody watching.
  if (count == 0) { channelCount = 0; return true; }

  Channel tmp[MAX_CH];
  for (uint8_t i = 0; i < count; i++) {
    tmp[i].potPin   = EEPROM.read(a++);
    tmp[i].servoPin = EEPROM.read(a++);
    tmp[i].limitLo  = EEPROM.read(a++);
    tmp[i].limitHi  = EEPROM.read(a++);
    tmp[i].enabled  = true;
    // Not stored, but set anyway. startChannel() overwrites both from a live
    // reading before anything uses them - this is so a future reordering of
    // setup() cannot end up mapping a servo from an uninitialised value.
    tmp[i].filtered = 0.0f;
    tmp[i].angle    = 90;

    if (tmp[i].potPin > MAX_POT_PIN)         return false;
    if (tmp[i].servoPin < MIN_SERVO_PIN ||
        tmp[i].servoPin > MAX_SERVO_PIN)     return false;
    if (tmp[i].limitHi > 180)                return false;
    if (tmp[i].limitLo >= tmp[i].limitHi)    return false;

    for (uint8_t j = 0; j < i; j++) {
      if (tmp[j].potPin   == tmp[i].potPin)   return false;
      if (tmp[j].servoPin == tmp[i].servoPin) return false;
    }
  }

  for (uint8_t i = 0; i < count; i++) ch[i] = tmp[i];
  channelCount = count;
  return true;
}


/* -----------------------------------------------------------------------------
   WHY 115200 AND NOT 9600

   The old single-servo sketch ran at 9600. Eight channels reporting every 60ms
   is about 5 kB/s, and 9600 baud only carries 0.96 kB/s - the serial buffer
   backs up and readings arrive later and later until the app looks frozen. The
   PC app is set to 115200 to match.

   If the app connects but shows nothing, a baud mismatch is the first thing to
   check: it means an older sketch is still on the board. Re-upload this one.
   ----------------------------------------------------------------------------- */
