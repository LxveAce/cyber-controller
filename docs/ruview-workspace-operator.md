# Use the RuView workspace

The RuView view shows what your own RuView sensing server reports and works its recorder. RuView is a Wi-Fi sensing server that you run yourself, on this computer or on your network. The view reads it and starts and stops its recordings. It can also request calibration and read the server's capabilities.

## Connect to your server

1. Enter the server's address in **RuView server address**, for example `http://127.0.0.1:8080`. Only an address on this computer or a private network is taken.
2. If the server was started with a token, enter it in **Token, if the server wants one**.
3. Select **Save**.

The app keeps the token and shows it masked. The page is never sent the token itself. An empty address removes the server and its token. A token is not carried over to another address.

Save a named profile to switch between servers. Check the selected profile and its available operations before starting work.

## Read what the server reports

The view asks the server every two seconds while it is shown. It says which source the server reads from: "Simulation" for generated data, "Live" only when the server calls its source live and verified, and "Unknown" with the server's own word for a source state the app does not know.

A value the server did not report is shown as unknown, not as zero. When the server stops answering, the last values stay, and after ten seconds they are marked stale. A stale value is not a new reading. Vital signs, when the server gives them, are the server's estimates. They are not a diagnosis.

Check the age of pose and training results. The catalog shows the selected model and LoRA profiles when the server reports them. A calibration request and the measured calibration state are separate. Check the state after requesting a start or stop.

## Start a recording

1. Type a name in **Name for a new recording**. It starts with a letter or a digit and has letters, digits, dots, underscores or hyphens. Blanks at the ends are removed before it is sent.
2. Select **Start**.

The app adds `_` and six characters that no recording on the server's list has, so `walk` is started as a name like `walk_3f9a2c`. The answer names the recording as it was started. With these seven characters a name can have up to 57 characters. The app reads the server's list just before the start. A recording another program starts under the same name between that look and the start can still be written over, and only the server could rule that out. If the list cannot be read, or holds a row the app cannot read, the start still goes and the answer says the name was not checked.

To send the name as typed, tick **Use this exact name**. The name can then have up to 64 characters, and a name already on the server's list is refused. So is the start when the list cannot be read whole. If another program records under that name at the same moment, the server writes over that recording and still answers that it started. The box is unticked with every start, so each tick is for one start.

Review the proposed name before sending it. The app checks the name again at start. The local history holds up to 1,024 Start requests, including unanswered requests. A name in this history does not prove that a file exists on the server.

The server records one recording at a time. If it is already recording, the answer names that recording and nothing new is started.

## Stop a recording

Select the Stop button. It reads **Stop recording**, or Stop with the name of the recording the app knows of. The server stops whatever it is recording at that moment. It cannot be told which recording to stop, and it has no way to say what it is recording, so the name on the button is only what the app last learned from a start or a stop.

## When the app cannot tell what happened

A start or a stop can end with no answer the app can read: the connection broke, the server did not answer in time, or the reply was not one a RuView server sends. The server may have done what was asked. The app does not send the request again by itself. The page says the same when it gets no answer it can read from the app itself: nothing is known about what the server did. It then names the exact name it sent, or the typed name the app adds `_` and six characters to.

- After a start, the answer says that the app cannot tell whether the server began recording, and names the recording as it was sent. Select **Refresh list** and look for that name before you start again. A recording that is still being written is on the list too.
- After a stop, the answer says that the app cannot tell whether the recording stopped. The list cannot tell you either, since a recording still being written is listed as well. If nothing should be recording, select **Stop recording** again. The server then stops whatever it is recording, which can be a recording another program started in the meantime. If it is recording nothing, it says so, and that is not an error.

In both cases the Stop button goes back to **Stop recording**, and stays so until a start or a stop is answered.

The app reads the answers of the RuView server as the server gives them. When the server turns a request away, the app says it was refused. If a proxy or another program between the app and the server changes an answer, the app cannot know that.

## Recordings on the server

The list shows each recording with its frames, its size and when it was last written. It is read when the view opens, and again after a start or a stop unless the server could not be reached or turned the request away. Select **Refresh list** to read it again. It is not read on every poll, because the server reads every recording file to make it. A list that could not be read says why. It is not an empty list.

This app does not delete recordings and keeps no limits on them. Recordings are kept, deleted and limited on the RuView server, with its own tools, by the person who runs it. The server version this app was written for cannot delete a recording on request and sets no limit on the number or size of recordings.

## Leave

Closing the page, leaving the view or changing the server address does not stop a recording. Stop it first if it should not go on.

## Keep private information private

Use only a source you are allowed to observe. Keep the server's token out of screenshots and shared logs.
