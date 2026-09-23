# Timepiece Fixr Bot

This bot monitors the Fixr page for Timepiece events and sends a Discord notification when new tickets drop. It uses `curl_cffi` to reliably bypass Cloudflare protections.

## How to Deploy 24/7 (Free & Easy)

The easiest way to keep this bot running 24/7 is to host it on a service like [Render.com](https://render.com). Here are the step-by-step instructions:

### Step 1: Upload Your Code to GitHub
1. Go to [GitHub](https://github.com/) and create a free account if you don't have one.
2. Create a new "Repository" (think of it as a folder for your project).
3. Upload these three files to your new repository:
   - `tp_bot.py`
   - `requirements.txt`
   - `README.md` (optional)

### Step 1.5: Get a Discord Webhook URL
To allow the bot to send messages to your Discord server:
1. In your Discord server, go to Server Settings > Integrations > Webhooks.
2. Click "New Webhook".
3. Name it and choose the channel where you want the bot to post.
4. Click "Copy Webhook URL". Keep this URL handy for the next step.

### Step 2: Deploy on Render
1. Go to [Render.com](https://render.com) and create a free account (you can sign in with your GitHub).
2. Click **New +** at the top right and select **Web Service**.
3. Connect your GitHub account and select the repository you just created.
4. Fill in the following details:
   - **Name:** Choose any name (e.g., `fixr-bot`)
   - **Language:** `Python`
   - **Branch:** `main` (or whatever your default branch is)
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `python tp_bot.py`
5. Scroll down to **Advanced** and add an **Environment Variable**:
   - **Key:** `DISCORD_WEBHOOK`
   - **Value:** (paste the Discord Webhook URL you copied earlier)
6. Select the **Free** plan.
7. Click **Create Web Service**.

### Step 3: Keep It Awake (Important!)
Free Render services go to sleep if they don't receive web traffic for 15 minutes. To keep your bot running 24/7:
1. Once your Render service is deployed, copy the **URL** they give you (it looks like `https://your-bot-name.onrender.com`).
2. Go to a free ping service like [cron-job.org](https://cron-job.org/) or [UptimeRobot](https://uptimerobot.com/).
3. Create a free account and set up a new "Monitor" or "Cron Job".
4. Set it to ping your Render URL every **10 minutes**.
5. This will keep your bot awake permanently!

That's it! Your bot is now running in the cloud 24/7, constantly checking for ticket drops.
