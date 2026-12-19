using System;
using System.IO;
using System.Reflection;
using Avalonia.Controls;
using Avalonia.Threading;
using MFAAvalonia.Pcr;

internal static class PcrCharacterDataStartupChecks
{
    internal static void Run()
    {
        var checks = 0;
        void Require(bool value, string message)
        {
            if (!value) throw new InvalidOperationException("character_data_startup: " + message);
            checks++;
        }

        var button = new Button { Content = "开始任务" };
        var owner = new Window
        {
            Width = 320,
            Height = 200,
            Content = button,
            ShowInTaskbar = false,
            ShowActivated = false,
            Opacity = 0,
        };
        try
        {
            owner.Show();
            Dispatcher.UIThread.RunJobs();
            Require(owner.IsEnabled && owner.IsHitTestVisible && button.IsEffectivelyEnabled,
                "owner starts interactive");

            var gate = new PcrStartupWindowGate(owner);
            gate.Freeze();
            Dispatcher.UIThread.RunJobs();
            Require(gate.IsActive, "gate is active while loading");
            Require(!owner.IsEnabled && !owner.IsHitTestVisible && !button.IsEffectivelyEnabled,
                "window and content are disabled while loading");

            owner.Close();
            Dispatcher.UIThread.RunJobs();
            Require(owner.IsVisible, "close is rejected while frozen");

            gate.Freeze();
            gate.Release();
            Dispatcher.UIThread.RunJobs();
            Require(!gate.IsActive && owner.IsEnabled && owner.IsHitTestVisible && button.IsEffectivelyEnabled,
                "window and content are restored after loading");
            gate.Release();
            owner.Close();
            Dispatcher.UIThread.RunJobs();
            Require(!owner.IsVisible, "owner can close after release");

            var alreadyDisabled = new Window
            {
                Width = 200,
                Height = 100,
                IsEnabled = false,
                ShowInTaskbar = false,
                ShowActivated = false,
                Opacity = 0,
            };
            try
            {
                alreadyDisabled.Show();
                Dispatcher.UIThread.RunJobs();
                var preserve = new PcrStartupWindowGate(alreadyDisabled);
                preserve.Freeze();
                preserve.Release();
                Dispatcher.UIThread.RunJobs();
                Require(!alreadyDisabled.IsEnabled, "release preserves a previously disabled owner");
            }
            finally
            {
                alreadyDisabled.Close();
                Dispatcher.UIThread.RunJobs();
            }

            var repositoryField = typeof(PcrAlphaOwner).GetField("repository",
                BindingFlags.Static | BindingFlags.NonPublic)!;
            var gateField = typeof(PcrCharacterDataOwner).GetField("startupGate",
                BindingFlags.Static | BindingFlags.NonPublic)!;
            var originalRepository = (string)repositoryField.GetValue(null)!;
            var missingRoot = Path.Combine(Path.GetTempPath(), "pcr-empty-pack-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(missingRoot);
            var pendingOwner = new Window
            {
                Width = 200,
                Height = 100,
                ShowInTaskbar = false,
                ShowActivated = false,
                Opacity = 0,
            };
            try
            {
                repositoryField.SetValue(null, missingRoot);
                PcrCharacterDataOwner.PrepareStartup(pendingOwner);
                Require(!pendingOwner.IsEnabled && !pendingOwner.IsHitTestVisible,
                    "missing pack freezes the owner before it is shown");
                pendingOwner.Show();
                Dispatcher.UIThread.RunJobs();
                Require(pendingOwner.IsVisible && !pendingOwner.IsEnabled,
                    "frozen owner stays noninteractive when shown");
                var pendingGate = (PcrStartupWindowGate?)gateField.GetValue(null);
                Require(pendingGate is { IsActive: true }, "missing pack arms the startup gate");
                pendingGate!.Release();
                gateField.SetValue(null, null);
                pendingOwner.Close();
                Dispatcher.UIThread.RunJobs();
                Require(!pendingOwner.IsVisible, "owner closes after startup gate release");
            }
            finally
            {
                gateField.SetValue(null, null);
                repositoryField.SetValue(null, originalRepository);
                if (pendingOwner.IsVisible) pendingOwner.Close();
                Dispatcher.UIThread.RunJobs();
                Directory.Delete(missingRoot, recursive: true);
            }

            Console.WriteLine($"PCR character data startup gate checks passed: {checks}; game inputs=0");
        }
        finally
        {
            if (owner.IsVisible) owner.Close();
            Dispatcher.UIThread.RunJobs();
        }
    }
}
