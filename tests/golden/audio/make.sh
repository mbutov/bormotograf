#!/bin/sh
# Эталонные файлы tests/golden/audio (README.md рядом). Фразы - bormo say,
# голос Piper dmitri:
#   bormo say -o a.wav "Сегодня хорошая погода, пойдём гулять в парк."
#   bormo say -o b.wav "Завтра утром мы поедем на дачу."
# Затем в каталоге с a.wav, b.wav и этим файлом (ffmpeg с libfdk_aac):
#   docker run --rm -v $PWD:/w -w /w --user $(id -u):$(id -g) \
#       --entrypoint sh lscr.io/linuxserver/ffmpeg make.sh
# Файлы - в out/.
set -e
F="ffmpeg -hide_banner -v error -y -fflags +bitexact -flags:a +bitexact"
O=out
mkdir -p $O
# фраза в форматах и кодеках
$F -i a.wav -ac 1 -ar 48000 -c:a libopus -b:a 32k $O/voice.ogg
$F -i a.wav -c:a libvorbis -q:a 0 $O/vorbis.ogg
$F -i a.wav -c:a aac -b:a 40k $O/aac-lc.m4a
$F -i a.wav -ar 44100 -c:a libfdk_aac -profile:a aac_he -b:a 24k $O/he-aac.m4a
$F -i a.wav -ar 44100 -ac 2 -c:a libfdk_aac -profile:a aac_he_v2 -b:a 24k $O/he-aac-v2.m4a
$F -i a.wav -c:a libmp3lame -b:a 32k $O/phrase.mp3
$F -i a.wav -ar 16000 -c:a pcm_s16le $O/mono-16k.wav
$F -i a.wav -ar 44100 -ac 2 -c:a pcm_u8 $O/stereo-44k.wav
$F -i a.wav -ar 8000 -c:a pcm_s16le $O/phone-8k.wav
$F -i a.wav -ar 16000 -c:a flac $O/phrase.flac
$F -i a.wav -c:a libopus -b:a 24k $O/phrase.webm
# видео: маленький кадр и звук
V="-f lavfi -i color=c=gray:s=64x48:r=5"
$F $V -i a.wav -shortest -c:v libx264 -preset veryfast -crf 40 -c:a aac -b:a 40k $O/video.mp4
$F $V -i a.wav -shortest -c:v libx264 -preset veryfast -crf 40 -c:a aac -b:a 40k $O/video.mkv
$F -f lavfi -i color=c=gray:s=64x48:r=5:d=2 -c:v libx264 -preset veryfast -crf 40 $O/screen.mkv
# Opus в Ogg под чужим расширением, обрезанные файлы, текст
cp $O/voice.ogg $O/voice-named.mp3
head -c $(( $(wc -c < $O/phrase.mp3) / 2 )) $O/phrase.mp3 > $O/cut.mp3
head -c $(( $(wc -c < $O/voice.ogg) / 2 )) $O/voice.ogg > $O/cut.ogg
printf 'заметки, а не звук\n' > $O/notes.txt
# два потока Ogg подряд, у каждого свой номер
$F -i a.wav -ac 1 -ar 48000 -c:a libopus -b:a 32k -serial_offset 1 first.ogg
$F -i b.wav -ac 1 -ar 48000 -c:a libopus -b:a 32k -serial_offset 7 second.ogg
cat first.ogg second.ogg > $O/joined.ogg
# a, b, a по 4 с; список правок переписать потом: montage.py all.m4a out/montage.m4a 4:3 0:3
$F -i a.wav -i b.wav -i a.wav -filter_complex "[0:a]apad=whole_dur=4[x];[1:a]aresample=16000,apad=whole_dur=4[y];[x][y][2:a]concat=n=3:v=0:a=1" \
   -ac 1 -ar 16000 -c:a aac -b:a 24k all.m4a
# запись звонка bormo record: микрофон - фраза a с 0.5 с, собеседники - фраза b с 3.5 с
$F -i a.wav -af adelay=500,apad=whole_dur=8 -ar 48000 -c:a libopus -b:a 24k mic.mka
$F -i b.wav -af adelay=4500,apad=whole_dur=8 -ar 48000 -c:a libopus -b:a 24k them.mka
$F -i mic.mka -i them.mka -filter_complex "[0:a][1:a]amix=inputs=2:normalize=0[m]" \
   -map 0:a -map 1:a -map "[m]" -c:a libopus -b:a 24k \
   -metadata:s:a:0 title=микрофон -metadata:s:a:1 title=собеседники -metadata:s:a:2 title=вместе $O/call.mka
# недописанная запись: без длительности и индекса (запись в канал), оборвана посреди блока
$F -i mic.mka -i them.mka -map 0:a -map 1:a -c copy \
   -metadata:s:a:0 title=микрофон -metadata:s:a:1 title=собеседники -f matroska - > unfinished.mka
head -c $(( $(wc -c < unfinished.mka) * 3 / 4 )) unfinished.mka > $O/unfinished.mka
# две дорожки без названий: фраза a на первой, b на второй позже
$F -i mic.mka -i them.mka -map 0:a -map 1:a -c copy $O/two-tracks.mka
# дорожки "вместе" (фраза a) и "другое" (фраза b)
$F -i mic.mka -i them.mka -map 0:a -map 1:a -c copy \
   -metadata:s:a:0 title=вместе -metadata:s:a:1 title=другое $O/mix-and-other.mka
# минута: фраза a на 00:50, до неё тишина
L="-af adelay=50000,apad=whole_dur=60"
$F -i a.wav $L -ac 1 -ar 48000 -c:a libopus -b:a 16k -dtx 1 $O/long.ogg
$F -i a.wav $L -ar 16000 -c:a aac -b:a 16k $O/long.m4a
$F -i a.wav $L -ar 16000 -c:a libmp3lame -b:a 16k $O/long.mp3
rm -f mic.mka them.mka unfinished.mka first.ogg second.ogg
