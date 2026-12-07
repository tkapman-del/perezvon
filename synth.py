"""Встроенный синтезатор рингтонов «Свой рингтон».

Все мелодии оригинальные и рендерятся на лету: никаких чужих файлов и лицензий.
"""
import random
import wave

import numpy as np

SR = 44100


def mtof(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def _t(dur):
    return np.arange(int(SR * dur)) / SR


def _env(n, attack=0.004, decay=1.0):
    t = np.arange(n) / SR
    a = np.clip(t / max(attack, 1e-4), 0, 1)
    return a * np.exp(-t / decay)


# ---------------------------------------------------------------- инструменты
def inst_marimba(f, dur, v):
    t = _t(dur)
    s = (np.sin(2 * np.pi * f * t)
         + 0.35 * np.sin(2 * np.pi * 4 * f * t) * np.exp(-t / 0.05)
         + 0.08 * np.sin(2 * np.pi * 9.9 * f * t) * np.exp(-t / 0.015))
    return v * s * _env(len(t), 0.002, 0.45)


def inst_kalimba(f, dur, v):
    t = _t(dur)
    s = (np.sin(2 * np.pi * f * t)
         + 0.25 * np.sin(2 * np.pi * 5.4 * f * t) * np.exp(-t / 0.08)
         + 0.1 * np.sin(2 * np.pi * 2 * f * t) * np.exp(-t / 0.3))
    return v * s * _env(len(t), 0.001, 0.7)


def inst_bell(f, dur, v):
    t = _t(dur)
    idx = 2.2 * np.exp(-t / 0.6)
    s = np.sin(2 * np.pi * f * t + idx * np.sin(2 * np.pi * 3.5 * f * t))
    s += 0.3 * np.sin(2 * np.pi * 2.0 * f * t) * np.exp(-t / 0.9)
    return v * 0.8 * s * _env(len(t), 0.002, 1.4)


def inst_glass(f, dur, v):
    t = _t(dur)
    s = (np.sin(2 * np.pi * f * t) * np.exp(-t / 1.6)
         + 0.5 * np.sin(2 * np.pi * 2.76 * f * t) * np.exp(-t / 0.6)
         + 0.25 * np.sin(2 * np.pi * 5.4 * f * t) * np.exp(-t / 0.25))
    return v * 0.8 * s * _env(len(t), 0.003, 10)


def inst_vibes(f, dur, v):
    t = _t(dur)
    trem = 1 - 0.25 * (0.5 + 0.5 * np.sin(2 * np.pi * 5.5 * t))
    s = np.sin(2 * np.pi * f * t) + 0.18 * np.sin(2 * np.pi * 4 * f * t) * np.exp(-t / 0.2)
    return v * s * trem * _env(len(t), 0.003, 1.6)


def inst_chip(f, dur, v):
    t = _t(dur)
    s = np.zeros_like(t)
    for k in range(1, 16, 2):
        if k * f > SR / 2.5:
            break
        s += np.sin(2 * np.pi * k * f * t) / k
    n = len(t)
    env = np.ones(n)
    rel = int(0.02 * SR)
    hold = max(n - rel, 1)
    env[hold:] = np.linspace(1, 0, n - hold)
    env *= np.clip(np.arange(n) / (0.002 * SR), 0, 1)
    return v * 0.55 * s * env * np.exp(-t / 0.6)


def inst_pluck(f, dur, v):
    t = _t(dur)
    s = np.zeros_like(t)
    for k in range(1, 12):
        if k * f > SR / 2.5:
            break
        s += (1 / k) * np.sin(2 * np.pi * k * f * t * (1 + 0.0004 * k)) * np.exp(-t * (1.2 + 1.6 * k))
    return v * s * _env(len(t), 0.001, 3)


def inst_piano(f, dur, v):
    t = _t(dur)
    s = np.zeros_like(t)
    for k in range(1, 9):
        fk = k * f * np.sqrt(1 + 0.0002 * k * k)
        if fk > SR / 2.5:
            break
        s += (0.8 ** k) * np.sin(2 * np.pi * fk * t) * np.exp(-t * (0.8 + 0.9 * k))
    return v * 0.9 * s * _env(len(t), 0.002, 2.5)


def inst_pad(f, dur, v):
    t = _t(dur)
    s = (np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * f * 1.004 * t)
         + 0.3 * np.sin(2 * np.pi * 2 * f * t))
    n = len(t)
    a = np.clip(t / 0.25, 0, 1)
    r = np.clip((dur - t) / 0.4, 0, 1)
    return v * 0.5 * s * a * r


def inst_sine(f, dur, v):
    t = _t(dur)
    return v * np.sin(2 * np.pi * f * t) * _env(len(t), 0.003, 0.9)


INSTRUMENTS = {
    "marimba": ("Маримба", inst_marimba),
    "kalimba": ("Калимба", inst_kalimba),
    "bell": ("Колокол", inst_bell),
    "glass": ("Стекло", inst_glass),
    "vibes": ("Вибрафон", inst_vibes),
    "chip": ("8-бит", inst_chip),
    "pluck": ("Гитара", inst_pluck),
    "piano": ("Пианино", inst_piano),
    "pad": ("Пэд", inst_pad),
    "sine": ("Синус", inst_sine),
}


# ---------------------------------------------------------------- рендер
def _reverb(x, seconds=1.2, wet=0.18, seed=1):
    if wet <= 0:
        return np.stack([x, x])
    rng = np.random.default_rng(seed)
    n = int(SR * seconds)
    tt = np.arange(n) / SR
    out = []
    for ch in range(2):
        ir = rng.standard_normal(n) * np.exp(-tt / (seconds / 5))
        ir[: int(0.01 * SR)] = 0
        ir /= np.sqrt(np.sum(ir ** 2))
        L = len(x) + n
        nfft = 1 << (L - 1).bit_length()
        y = np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(ir, nfft), nfft)[: len(x)]
        out.append(x + wet * y)
    return np.stack(out)


def render(notes, bpm, inst, gap=1.2, reverb=0.18, rev_len=1.2, tail=1.0):
    """notes: [(beat, midi, beats, vel)] -> stereo float array (2, n)."""
    fn = INSTRUMENTS[inst][1] if isinstance(inst, str) else inst
    spb = 60.0 / bpm
    end = max(b + l for b, _, l, _ in notes) * spb
    total = end + tail + gap
    buf = np.zeros(int(SR * total) + SR)
    for b, m, l, v in notes:
        start = int(b * spb * SR)
        dur = max(l * spb, 0.05) + tail
        if isinstance(m, (list, tuple)):
            sig = sum(fn(mtof(mm), dur, v) for mm in m) / max(1, len(m) ** 0.5)
        else:
            sig = fn(mtof(m), dur, v)
        buf[start:start + len(sig)] += sig[: len(buf) - start]
    buf = buf[: int(SR * total)]
    st = _reverb(buf, rev_len, reverb)
    # мягкий фейд в конце, чтобы петля не щёлкала
    fade = int(0.05 * SR)
    st[:, -fade:] *= np.linspace(1, 0, fade)
    peak = np.max(np.abs(st)) or 1
    st = np.tanh(1.2 * st / peak) / np.tanh(1.2) * 0.89
    return st


def trill(f1, f2, on, off, reps, rate=22, gap=2.0):
    """Электронная «трель» — классический звонок без мелодии."""
    seg = []
    for _ in range(reps):
        t = _t(on)
        gate = (np.sin(2 * np.pi * rate * t) > 0).astype(float)
        gate = np.convolve(gate, np.ones(60) / 60, mode="same")
        s = (np.sin(2 * np.pi * f1 * t) + np.sin(2 * np.pi * f2 * t)) * 0.5 * gate
        s *= np.clip(t / 0.01, 0, 1) * np.clip((on - t) / 0.01, 0, 1)
        seg += [s, np.zeros(int(off * SR))]
    seg.append(np.zeros(int(gap * SR)))
    x = np.concatenate(seg)
    st = _reverb(x, 0.6, 0.08)
    return st / (np.max(np.abs(st)) or 1) * 0.85


def save_wav(path, st):
    data = (np.clip(st.T, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())


# ---------------------------------------------------------------- подборка
def _seq(pattern, step=0.5, vel=0.8, length=None):
    """pattern: список midi или None (пауза) по равным шагам."""
    out = []
    for i, m in enumerate(pattern):
        if m is None:
            continue
        acc = 1.0 if i % 4 == 0 else 0.85
        out.append((i * step, m, length or step, vel * acc))
    return out


def preset_list():
    C5, D5, E5, F5, G5, A5, B5, C6 = 72, 74, 76, 77, 79, 81, 83, 84
    P = []
    P.append(("morning", "Утренний кофе", "Маримба, светлое арпеджио",
              lambda: render(_seq([C5, E5, G5, A5, G5, E5, C6, None, A5, G5], 0.5), 150, "marimba", gap=1.0)))
    P.append(("drops", "Капель", "Калимба, падающие капли",
              lambda: render(_seq([A5 + 12, E5 + 12, D5 + 12, A5, None, E5 + 12, D5 + 12, B5, A5], 0.5), 140, "kalimba", gap=1.2, reverb=0.25)))
    P.append(("bells", "Колокольчики", "Три мягких удара колокола",
              lambda: render([(0, G5, 1, 0.8), (1, E5, 1, 0.75), (2, C6, 2, 0.9)], 100, "bell", gap=1.5, reverb=0.25, rev_len=1.8)))
    P.append(("glass", "Хрусталь", "Стеклянные искры, высоко и тихо",
              lambda: render(_seq([E5 + 12, B5, G5 + 12, None, D5 + 12, B5, E5 + 12], 0.5, 0.7), 130, "glass", gap=1.4, reverb=0.3, rev_len=2.0)))
    P.append(("lounge", "Лаунж", "Вибрафон, джазовый аккорд",
              lambda: render(_seq([62, 65, 69, 72, 76, None, 74, 72], 0.5, 0.8, 1.5), 110, "vibes", gap=1.3, reverb=0.22)))
    P.append(("retro", "Ретро 8-бит", "Бодрое чиптюн-арпеджио",
              lambda: render(_seq([C5, E5, G5, C6, G5, E5, C5, None, D5, F5, A5, D5 + 12], 0.25, 0.6), 150, "chip", gap=1.0, reverb=0.08)))
    P.append(("piano", "Этюд", "Пианино, спокойная фраза",
              lambda: render([(0, 64, 0.5, 0.7), (0.5, 67, 0.5, 0.7), (1, 72, 1, 0.8), (2, 71, 0.5, 0.7),
                              (2.5, 67, 0.5, 0.65), (3, [60, 64, 69], 2, 0.75)], 104, "piano", gap=1.4, reverb=0.22)))
    P.append(("guitar", "Гитара у костра", "Перебор ля минор",
              lambda: render(_seq([57, 64, 69, 72, 76, 72, 69, 64], 0.5, 0.8, 2), 132, "pluck", gap=1.0, reverb=0.15)))
    P.append(("oldphone", "Старый телефон", "Механическая трель без мелодии",
              lambda: trill(1100, 1380, 1.0, 0.35, 2, rate=24, gap=1.8)))
    P.append(("office", "Офисная трель", "Короткие электронные гудки",
              lambda: trill(620, 780, 0.35, 0.15, 3, rate=16, gap=1.6)))
    P.append(("calm", "Тихий час", "Очень мягкий, для тихих часов",
              lambda: render([(0, [60, 67], 2, 0.6), (2, [62, 69], 2, 0.55), (4, [64, 71], 3, 0.55)], 80, "pad", gap=1.5, reverb=0.3, rev_len=2.2, tail=0.6)))
    P.append(("sunny", "Солнечный", "Маримба вприпрыжку, фа мажор",
              lambda: render(_seq([65, 69, 72, 69, 74, 72, 69, 65, None, 72, 77], 0.25, 0.85), 120, "marimba", gap=1.0)))
    P.append(("space", "Космос", "Колокол и стекло с большим эхом",
              lambda: render([(0, 67, 1, 0.8), (1.5, 74, 1, 0.7), (3, 79, 1, 0.75), (4.5, 86, 2, 0.6)], 110, "glass", gap=1.0, reverb=0.4, rev_len=2.8)))
    P.append(("dingdong", "Вежливый", "Двухнотный «динь-дон»",
              lambda: render([(0, 76, 1, 0.85), (1, 72, 2, 0.85)], 96, "kalimba", gap=1.8, reverb=0.2)))
    P.append(("sonar", "Сонар", "Одиночный пинг с эхом, едва слышно",
              lambda: render([(0, 81, 1, 0.8)], 60, "sine", gap=1.2, reverb=0.45, rev_len=2.5, tail=1.5)))
    P.append(("tick", "Тик-так", "Деревянный ритм, нейтрально",
              lambda: render(_seq([84, 79, 84, 79, None, 84, 79, 84], 0.25, 0.8), 140, "marimba", gap=1.2, reverb=0.1)))
    P.append(("wait", "Второй звонок", "Два тихих сигнала (для ожидающего вызова)",
              lambda: render([(0, 81, 0.5, 0.6), (0.6, 81, 0.5, 0.6)], 120, "sine", gap=3.0, reverb=0.1, tail=0.4)))
    return P


# ---------------------------------------------------------------- генератор
SCALES = {
    "мажорная пентатоника": [0, 2, 4, 7, 9],
    "минорная пентатоника": [0, 3, 5, 7, 10],
    "мажор": [0, 2, 4, 5, 7, 9, 11],
    "дорийский": [0, 2, 3, 5, 7, 9, 10],
    "лидийский": [0, 2, 4, 6, 7, 9, 11],
}
ADJ = ["Весёлый", "Сонный", "Хитрый", "Звонкий", "Тёплый", "Ночной", "Летний", "Бодрый", "Ленивый",
       "Мятный", "Солнечный", "Тихий", "Лесной", "Морской", "Северный", "Пушистый"]
NOUN = ["енот", "дятел", "чайник", "трамвай", "кит", "ёж", "маяк", "ручей", "кот", "робот",
        "колибри", "бобр", "пингвин", "фонарь", "лис", "чиж"]
MELODIC = ["marimba", "kalimba", "bell", "glass", "vibes", "chip", "pluck", "piano"]


def generate(seed=None):
    """Случайный, но воспроизводимый по seed рингтон. Возвращает (name, desc, stereo)."""
    if seed is None:
        seed = random.randrange(1, 10 ** 9)
    rng = random.Random(seed)
    inst = rng.choice(MELODIC)
    scale_name = rng.choice(list(SCALES))
    scale = SCALES[scale_name]
    root = rng.randint(60, 70)
    bpm = rng.randint(108, 168)
    pool = [root + 12 * o + s for o in (0, 1) for s in scale] + [root + 24]

    def motif(n):
        idx = rng.randrange(len(pool) // 2, len(pool) - 2)
        out = []
        for _ in range(n):
            idx = max(0, min(len(pool) - 1, idx + rng.choice([-2, -1, -1, 1, 1, 2, 3])))
            out.append(pool[idx])
        return out

    a = motif(rng.choice([3, 4]))
    b = list(a)
    b[-1] = rng.choice([root + 12, root + 7, root + 19])
    step = rng.choice([0.25, 0.5, 0.5])
    notes, beat = [], 0.0
    for part in (a, b):
        for i, m in enumerate(part):
            l = step * rng.choice([1, 1, 1, 2]) if i < len(part) - 1 else step * 3
            notes.append((beat, m, l, 0.85 if i == 0 else rng.uniform(0.6, 0.8)))
            beat += l
        beat += step
    st = render(notes, bpm, inst, gap=rng.uniform(0.9, 1.5), reverb=rng.uniform(0.1, 0.3))
    name = f"{rng.choice(ADJ)} {rng.choice(NOUN)}"
    desc = f"{INSTRUMENTS[inst][0]}, {scale_name}, {bpm} bpm · #{seed}"
    return name, desc, st, seed
