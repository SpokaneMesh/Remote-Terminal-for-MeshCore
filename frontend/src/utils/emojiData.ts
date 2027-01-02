/**
 * Emoji offered by the desktop emoji picker (SpokaneMesh fork). A curated set
 * rather than the full Unicode list: each emoji costs 4+ bytes of a ~150-byte
 * LoRa message, so common ones matter. Names are for search.
 */
export interface EmojiEntry {
  e: string;
  n: string;
}

export interface EmojiCategory {
  id: string;
  label: string;
  icon: string;
  emojis: EmojiEntry[];
}

const list = (pairs: string): EmojiEntry[] =>
  pairs
    .trim()
    .split('\n')
    .map((line) => {
      const [e, ...name] = line.trim().split(' ');
      return { e, n: name.join(' ') };
    });

export const EMOJI_CATEGORIES: EmojiCategory[] = [
  {
    id: 'smileys',
    label: 'Smileys',
    icon: '😀',
    emojis: list(`
😀 grinning smile happy
😃 smiley happy
😄 smile laugh
😁 grin beaming
😆 laughing
😅 sweat smile relief
🤣 rofl rolling laughing
😂 joy tears laughing
🙂 slightly smiling
🙃 upside down
😉 wink
😊 blush smiling
😇 innocent halo angel
🥰 love hearts
😍 heart eyes love
🤩 star struck
😘 kiss
😋 yum tasty
😛 tongue
😜 winking tongue crazy
🤪 zany crazy
🤑 money
🤗 hug hugging
🤭 oops hand over mouth
🤫 shush quiet
🤔 thinking hmm
🤐 zipper mouth
🤨 raised eyebrow skeptical
😐 neutral
😑 expressionless
😶 no mouth speechless
😏 smirk
😒 unamused
🙄 eye roll
😬 grimace awkward
😌 relieved
😔 pensive sad
😪 sleepy
😴 sleeping zzz
😷 mask sick
🤒 thermometer sick
🤕 bandage hurt
🤢 nauseated sick
🤮 vomit
🥵 hot
🥶 cold freezing
🥴 woozy dizzy
😵 dizzy
🤯 mind blown exploding
🤠 cowboy
🥳 party celebrate
😎 cool sunglasses
🤓 nerd
🧐 monocle
😕 confused
😟 worried
🙁 frown
😮 open mouth surprised
😲 astonished shocked
😳 flushed embarrassed
🥺 pleading puppy eyes
😦 frowning
😨 fearful scared
😰 anxious sweat
😢 cry sad tear
😭 sob crying
😱 scream fear
😖 confounded
😣 persevering
😞 disappointed
😓 downcast sweat
😩 weary tired
😫 tired
🥱 yawn bored
😤 triumph huff
😡 angry pout rage
😠 angry mad
🤬 cursing swearing
😈 devil smiling
💀 skull dead
💩 poop
🤡 clown
👻 ghost
👽 alien
🤖 robot bot
`),
  },
  {
    id: 'people',
    label: 'Gestures',
    icon: '👍',
    emojis: list(`
👍 thumbs up yes ok like
👎 thumbs down no dislike
👌 ok hand perfect
✌️ victory peace
🤞 fingers crossed luck
🤙 call me shaka
👋 wave hello hi bye
🤚 raised back hand
✋ raised hand stop high five
🖐️ hand fingers
👏 clap applause
🙌 raised hands hooray
👐 open hands
🤝 handshake deal
🙏 pray thanks please
💪 muscle strong flex
👀 eyes look
👂 ear listen
🧠 brain
🫡 salute
🤷 shrug dunno
🤦 facepalm
🙋 raising hand
🙇 bow
👉 point right
👈 point left
👆 point up
👇 point down
☝️ index up
✍️ writing
`),
  },
  {
    id: 'hearts',
    label: 'Hearts & symbols',
    icon: '❤️',
    emojis: list(`
❤️ red heart love
🧡 orange heart
💛 yellow heart
💚 green heart
💙 blue heart
💜 purple heart
🖤 black heart
🤍 white heart
💔 broken heart
💯 hundred 100 perfect
✅ check yes done
✔️ check mark
❌ cross no wrong
❗ exclamation
❓ question
⚠️ warning caution
🚫 prohibited no
⛔ no entry
🆘 sos help emergency
🔴 red circle
🟠 orange circle
🟡 yellow circle
🟢 green circle
🔵 blue circle
⭐ star
✨ sparkles
🔥 fire lit hot
💥 boom collision
💤 zzz sleep
🎉 party popper tada celebrate
🎊 confetti
🏁 checkered flag finish
➡️ right arrow
⬅️ left arrow
⬆️ up arrow
⬇️ down arrow
🔁 repeat
🔄 refresh
🆗 ok button
🆕 new
`),
  },
  {
    id: 'mesh',
    label: 'Radio & tech',
    icon: '📡',
    emojis: list(`
📡 satellite antenna radio mesh
📻 radio
📶 signal bars antenna
🛰️ satellite
📱 phone mobile
💻 laptop computer
🖥️ desktop computer
⌨️ keyboard
🔋 battery
🪫 low battery
🔌 plug power
💡 light bulb idea
🔦 flashlight
🔧 wrench fix
🔨 hammer
🛠️ tools
⚙️ gear settings
🧰 toolbox
🪛 screwdriver
🔩 nut bolt
🧲 magnet
📍 pin location
🗺️ map
🧭 compass
⏰ alarm clock
⏱️ stopwatch
⌛ hourglass
📅 calendar
📢 loudspeaker announcement
🔔 bell notification
🔕 bell off mute
📝 memo note
📦 package
🔑 key
🔒 locked
🔓 unlocked
🆙 up
📈 chart up
📉 chart down
`),
  },
  {
    id: 'weather',
    label: 'Weather & nature',
    icon: '⛅',
    emojis: list(`
☀️ sun sunny
🌤️ sun small cloud
⛅ partly cloudy
🌥️ cloudy
☁️ cloud
🌦️ sun rain
🌧️ rain
⛈️ thunderstorm
🌩️ lightning
⚡ lightning high voltage
🌨️ snow cloud
❄️ snowflake cold
☃️ snowman
⛄ snowman
🌬️ wind
💨 dash wind
🌪️ tornado
🌫️ fog
🌈 rainbow
☔ umbrella rain
💧 droplet water
🌊 wave ocean
🌡️ thermometer temperature
🌙 moon night
⭐ star night
🌲 evergreen tree
🌳 tree
🌵 cactus
🌻 sunflower
🌸 blossom flower
🍁 maple leaf fall
🍂 fallen leaves autumn
⛰️ mountain
🏔️ snow mountain
🏕️ camping
🔥 fire wildfire
🐶 dog
🐱 cat
🐴 horse
🐮 cow
🦌 deer
🐻 bear
🐦 bird
🦅 eagle
🐟 fish
`),
  },
  {
    id: 'stuff',
    label: 'Food, travel & activities',
    icon: '☕',
    emojis: list(`
☕ coffee
🍵 tea
🍺 beer
🍻 cheers beers
🍷 wine
🥤 drink soda
🍕 pizza
🍔 burger
🌭 hot dog
🌮 taco
🍟 fries
🍩 donut
🍪 cookie
🎂 birthday cake
🍰 cake
🍎 apple
🥓 bacon
🍳 cooking egg breakfast
🚗 car
🚙 suv truck
🛻 pickup truck
🚚 truck delivery
🚜 tractor
🏍️ motorcycle
🚲 bicycle
✈️ airplane
🚁 helicopter
🚀 rocket
⛽ fuel gas
🚧 construction
🚨 police light siren
🏠 house home
🏡 house garden
🏢 office building
⛪ church
🏥 hospital
🏫 school
🎣 fishing
🏹 bow arrow hunting
⛺ tent
🎮 video game
🎵 music note
🎶 music
🏆 trophy
🥇 gold medal
⚽ soccer
🏈 football
🏀 basketball
⚾ baseball
`),
  },
];

export const ALL_EMOJI: EmojiEntry[] = EMOJI_CATEGORIES.flatMap((c) => c.emojis);

export function searchEmoji(query: string): EmojiEntry[] {
  const words = query.toLowerCase().trim().split(/\s+/).filter(Boolean);
  if (!words.length) return [];
  const seen = new Set<string>();
  return ALL_EMOJI.filter((entry) => {
    if (seen.has(entry.e)) return false;
    const hit = words.every((w) => entry.n.split(' ').some((n) => n.startsWith(w)));
    if (hit) seen.add(entry.e);
    return hit;
  });
}
