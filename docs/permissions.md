# Permissions

MQConduit asks before it does anything you haven't allowed. This stops an unknown device from controlling your computer.

## When it asks

The question appears at the top of the MQConduit window, along with a notification. You can choose:

- **Allow once:** run it this time only.
- **Allow…:** run it from now on. You choose how much to allow: just this action, this kind of action in one app, this kind in any app, or everything from this sender.
- **Block:** refuse it this time, or always refuse this kind of action from this sender.
- **Trust everything from this source:** offered the first time a sender shows up.

You have 30 seconds to answer. After that the action is dropped, and it never runs late.

## Good to know

- If you have both allowed and blocked something, the block wins.
- Scripts are always approved one at a time, even from a sender you trust.
- MQConduit recognizes senders by their network address. If a device's address changes, you are asked again, so give show computers fixed addresses. Everything sent over MQTT counts as one sender.
- Without a password, another device could pretend to be one you trust.
- Keys, text and clicks only go to the app that was in front, or under the click, when the action arrived. If you have switched to something else and MQConduit can't be sure, it drops the action.
- Nothing can press keys or click in MQConduit's own window. Other software running on your computer could still click Allow for you.

## Choosing what happens to new actions

Go to **Settings > Permissions > Actions with no rule**:

| Choice | What it does | Use it when |
|---|---|---|
| **Ask me** | Asks you each time | Setting up, or someone is at the computer |
| **Block and log** | Refuses anything you haven't allowed | Nobody will be at the computer |
| **Allow and log** | Runs everything you haven't blocked, scripts included | Only on a closed show network you trust |

Your saved choices are listed on the same page, each with a **Remove** button.

## Before a show

1. Send one action from each controller.
2. Choose **Trust everything from this source** for each one.
3. If nobody will be at the computer, switch to **Block and log**.

## Updating from an older version

Older versions ran everything without asking. After you update, every action is asked about until you allow it, so go through the steps above before your next show.

## Where your choices are kept

They are saved in a file called `permissions.json`, in the [MQConduit folder](settings.md). If that file is lost or damaged, MQConduit starts again with no saved choices and asks about everything. A damaged file is kept as `permissions.json.bad`.

Text that an action types for you is never saved there, and it is hidden in the log.
