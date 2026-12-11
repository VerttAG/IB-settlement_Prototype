# Co2Registry

Writes the CO₂ of single rides (booking legs) from the Vertt × SBB export on chain.

- A ride is keyed by `(booking_id, legs[].seq)` and can be recorded once (append-only).
- CO₂ is stored in whole grams: `legs[].co2_kg * 1000` (Python: `Leg.co2_grams`).
- The owner registers one reporter address per operator. Vertt reporters may only write
  `VerttRide` legs, SBB reporters only `Train` legs.
- Totals per booking (`co2OfBooking`) and per operator (`operatorCo2Grams`) are kept on chain.
- No customer data goes on chain.

## Commands

```sh
# first time after cloning (lib/ is not committed)
forge install foundry-rs/forge-std --no-git

forge build
forge test -vv

# local chain
anvil
VERTT_REPORTER=0x... SBB_REPORTER=0x... \
  forge script script/Co2Registry.s.sol:DeployCo2Registry --rpc-url http://127.0.0.1:8545 --private-key <owner key> --broadcast

# record one ride (BK-683206, leg 1, Vertt ride, 1.150 kg), signed with the Vertt reporter key
REGISTRY=0x... BOOKING_ID=BK-683206 LEG_SEQ=1 LEG_TYPE=1 CO2_GRAMS=1150 BOOKED_AT=1793019711 \
  forge script script/Co2Registry.s.sol:RecordRide --rpc-url http://127.0.0.1:8545 --private-key <vertt key> --broadcast

cast call $REGISTRY "getRide(string,uint8)((uint8,uint8,uint32,uint64,uint64,address))" BK-683206 1
```

`LEG_TYPE`: 0 = Train, 1 = VerttRide.
