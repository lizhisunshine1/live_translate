"""Generate an English test WAV with Windows SAPI (offline)."""
import os
import win32com.client

TEXT = (
    "So this is basically how the whole system works. We are going to talk about "
    "three different approaches to machine translation today. The results were "
    "surprising, to say the least. First, we need to understand what the encoder "
    "actually does when it processes a sentence. It reads the input one token at a "
    "time and builds up a hidden representation. Then the decoder uses that "
    "representation to produce the output, one word at a time."
)

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample_en.wav")

stream = win32com.client.Dispatch("SAPI.SpFileStream")
fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
fmt.Type = 22  # SAFT16kHz16BitMono
stream.Format = fmt
stream.Open(out, 3)  # SSFMCreateForWrite

voice = win32com.client.Dispatch("SAPI.SpVoice")
voice.AudioOutputStream = stream
voice.Rate = 0
voice.Speak(TEXT)
stream.Close()

print("written", out, os.path.getsize(out), "bytes")
