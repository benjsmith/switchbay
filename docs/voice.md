# Voice chat

Voice chat is a spoken conversation. Dictation is the microphone
beside it, and that still only types into the box. You send dictation
yourself. Voice chat listens, sends, and speaks the reply.

Both sit on the rail composer and on Zen chat. On a narrow window the
row wraps under the other composer controls. It does not cover the
text you are typing.

## Start and hang up

Click the waveform, **Start voice chat**, and allow the microphone if
the browser asks. Click it again to hang up. Dictation stops while
the call has the microphone, and works as before once you hang up.

The call stays on the thread it started on. Switching to another
thread does not move the call. The thread can only run one turn at
a time. If one is still going, the next thing you say waits, and
the status line says it is holding that until the turn finishes.
The call itself stays up.

## What is written in the thread

On the browser path, each thing you say is a chat message on that
thread, and the reply is written there and spoken.

On native voice, Grok Voice hears you and answers out loud. Only a
task it hands to the selected model is written into the thread.
The rest of the spoken exchange stays on the call. When that task
finishes, the whole written reply is spoken, including a reply that
had to wait for an earlier turn.

## Native voice

Native voice is Grok Voice. It is used when the selected provider is
**xAI Grok** and the selected model is grok-4.7 (or a grok-4.7
variant, or a Grok Voice model), and an xAI key is saved in Settings.

Grok Voice listens and speaks. The selected model still does the
work. A task that needs the workspace is handed to that model, which
keeps browser use and computer use. The call stays up while that turn
runs. This bills the key saved in Settings.

An `XAI_API_KEY` in the environment is not read for voice, and the
key is not sent to the page.

## Speaking through the browser

Every other selection speaks through the browser. Listening uses the
browser's speech recognition, which sends the microphone audio to
that browser's speech service. In Chrome that service is Google's.
Speaking the reply uses the browser's own speech synthesis, on this
machine. A line is sent after a short pause (about two thirds of a
second) once you stop talking. The reply is spoken a sentence at a
time as it arrives, so you hear the start before the rest is written.

Grok Build is the usual one. The `grok` command has no voice
channel. Its subcommands are login, models, sessions, and the other
text and tool commands. Voice chat in the Grok apps is the Agents
window, the IDE, the web app, and the iOS app, not the command
Switch Bay runs. So a Grok Build call stays on the subscription,
speaks through the browser, and does not call the Voice API. The
subscription still answers the turn. Install and sign-in are in
[Grok on the rail](grok.md).

If xAI is selected and no key is saved in Settings, the call also
speaks through the browser. Saving a key is what turns native voice
on. A key that exists only in the environment does not.

## The model warning

If the selected model is unlikely to handle voice chat, browser use,
or computer use, Switch Bay says so on the model picker and under the
composer. Turning more than one of those on names all of them. A
message you send while one of them is on says so again.

grok-4.7 does not warn. A local model does. So does a provider that
is not given tools.
