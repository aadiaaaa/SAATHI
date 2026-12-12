# Build checklist

## P0
- [ ] Backend starts and `/health` returns ok
- [ ] Register patient
- [ ] Book available slot
- [ ] Duplicate slot booking returns conflict
- [ ] Urgent request creates staff task
- [ ] Staff acknowledges and resolves task
- [ ] Records survive restart

## P1
- [ ] Returning patient verification
- [ ] Rescheduling preserves original booking if new slot is unavailable
- [ ] Voice input tested in Chrome
- [ ] English/Hindi/Kannada language handling tested
- [ ] Grounded knowledge responses

## P2
- [ ] Gemini tool calling
- [ ] ESP32 event reaches `/device-events`
- [ ] Duplicate hardware event is deduplicated
- [ ] Disconnection/reconnection test
